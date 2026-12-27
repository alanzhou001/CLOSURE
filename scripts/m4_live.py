"""Opt-in T26/T27. Five requests, disposable database, persistent independent budget.

Offline tests import only the policy and receipt checks. The live runner is opt-in. Run from a
clean checkout with PYTHONPATH=backend:. and a private credential file.
"""

import argparse
import fcntl
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from urllib.request import ProxyHandler, build_opener

from closure.chat_gateway import Gateway, Policy
from closure.contract import ROOT, VERSION
from closure.core import digest, stamp
from closure.db import connect
from closure.gateway import REQUEST_CAP
from tests.private_pg import private_pg

LEDGER = ROOT / ".evidence/live"
POLICY = dict(
    account="public-acceptance",
    provider="deepseek",
    credential_ref="local.deepseek",
    scope="public-test",
    endpoint="https://api.deepseek.com/chat/completions",
    model="deepseek-flash",
    declared_version="DeepSeek-V4.1-Flash-1214",
    input_price=300000,
    output_price=1200000,
    max_calls=12,
    max_micro_usd=100000,
)


def check(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def write(file, value):
    with file.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def read(file):
    return json.loads(file.read_text())


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def setup(key_path):
    path = LEDGER / "policy.json"
    journal = LEDGER / "dialogue-paid.jsonl"
    if not os.path.lexists(path):
        check(
            not any(LEDGER.glob("attempt-*")) and not os.path.lexists(journal), "Missing existing policy"
        )
        expires = stamp(datetime.now(UTC) + timedelta(hours=2))
        policy = Policy(**POLICY, expires=expires)
        write(path, policy.model_dump())
    gate = Gateway(path, key_path)
    gate.credential()
    check(gate.policy.model_dump(exclude={"expires"}) == POLICY, "The test policy has changed")
    count, committed = gate.counts()
    # Never allow an accidentally deleted counter to create another test allowance.
    for previous in LEDGER.glob("attempt-*"):
        check((previous / "counts.json").is_file(), "Reconcile the interrupted attempt first")
        check(read(previous / "counts.json")["after"] <= count, "The counter moved backwards")
    check(
        count + 5 <= 12 and committed + 5 * REQUEST_CAP <= 100000,
        "Insufficient remaining approval for five calls",
    )
    return path, gate, count


def collect(url):
    engine = connect(url)
    try:
        with engine.connect() as c:

            def rows(kind):
                return c.exec_driver_sql(
                    "SELECT id,data FROM resources WHERE kind=%s ORDER BY created_at,id", (kind,)
                ).all()

            links = dict(rows("connections"))
            calls = {d["work_id"]: d for _, d in rows("_m2_calls")}
            summary = []
            for work, d in rows("turns"):
                link = links[d["connection_id"]]
                call = calls.get(work, {})
                summary.append(
                    dict(
                        work=digest(work),
                        connection=digest(d["connection_id"]),
                        version=d["connection_version"],
                        limit=link["max_calls"],
                        limit_micro_usd=link["max_micro_usd"],
                        purpose=d["purpose"],
                        provider=d["provider"],
                        model=d["model"],
                        state=d["state"],
                        declared_version=link["declared_version"],
                        reported_model=call.get("reported_model"),
                        reason=d["reason"],
                        request=d["request_digest"],
                        receipt=d["receipt"],
                        fields=call.get("fields"),
                        ledger=call.get("state"),
                        ceiling_micro_usd=d["ceiling_micro_usd"],
                        input_tokens=d["input_tokens"],
                        output_tokens=d["output_tokens"],
                        actual_micro_usd=d["actual_micro_usd"],
                        elapsed_ms=call.get("elapsed_ms"),
                        started_at=d["started_at"],
                        ended_at=d["ended_at"],
                        matched=bool(call)
                        and all(
                            (
                                call["connection_id"] == d["connection_id"],
                                call["payload_digest"] == d["request_digest"],
                                call["receipt"] == d["receipt"],
                                call["policy"] == link["policy"],
                                call["input_tokens"] == d["input_tokens"],
                                call["output_tokens"] == d["output_tokens"],
                                call["actual_micro_usd"] == d["actual_micro_usd"],
                                call["ceiling_micro_usd"] == d["ceiling_micro_usd"] == REQUEST_CAP,
                            )
                        ),
                    )
                )
            return dict(
                calls=summary,
                ledger_entries=len(calls),
                projects=len(rows("projects")),
                threads=len(rows("conversations")),
                connections=len(links),
            )
    finally:
        engine.dispose()


def verify(result, entries, proof):
    calls = result["calls"]
    check(
        result["projects"] == 0 and result["threads"] == 1 and result["connections"] == 2,
        "Expected a single pre-project conversation and two profiles",
    )
    check(len(calls) == result["ledger_entries"] == len(entries) == 5, "Unexpected number of attempts")
    check(
        len({c["receipt"] for c in calls}) == 5 and all(c["receipt"] for c in calls),
        "Missing or duplicate provider receipts",
    )
    check(
        [c["purpose"] for c in calls] == ["probe", "probe", "dialogue", "dialogue", "dialogue"],
        "Purpose mismatch",
    )
    check([c["limit"] for c in calls] == [6, 3, 6, 3, 6], "Wrong route")
    check(len({c["connection"] for c in calls}) == 2, "Connection mismatch")
    check(
        proof["disconnect"]["accepted_work_sha256"] == calls[3]["work"]
        and proof["disconnect"]["receipt"] == calls[3]["receipt"],
        "Missing acknowledgement recovery",
    )
    for row, external in zip(calls, entries, strict=True):
        check(
            row["matched"] and row["state"] == "completed" and row["ledger"] == "confirmed",
            "Unsettled call",
        )
        check(
            row["reported_model"] == POLICY["model"]
            and row["declared_version"] == POLICY["declared_version"],
            "Unexpected model",
        )
        check(
            all(row[k] == external[k] for k in ("work", "request", "provider", "ceiling_micro_usd")),
            "Ledger mismatch",
        )
        check(row["actual_micro_usd"] is None, "An invoice was not expected")
        check(
            all(type(row[k]) is int for k in ("input_tokens", "output_tokens")), "Missing provider usage"
        )
        row["peak_bound_micro_usd"] = (
            row["input_tokens"] * POLICY["input_price"]
            + row["output_tokens"] * POLICY["output_price"]
            + 999999
        ) // 1000000
        check(row["peak_bound_micro_usd"] <= row["ceiling_micro_usd"], "Cost bound exceeded")


def launch(url, home, attempt, policy_file, key_path, log):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{s.getsockname()[1]}"
    # Only the controller gets the credential path. Playwright knows the loopback origin.
    env = {
        k: os.environ[k]
        for k in (
            "PATH",
            "HOME",
            "TMPDIR",
            "LANG",
            "LC_ALL",
            "CLOSURE_CHROME_CHANNEL",
            "PLAYWRIGHT_BROWSERS_PATH",
        )
        if k in os.environ
    }
    env.update(
        PYTHONPATH=f"{ROOT / 'backend'}:{ROOT}",
        CLOSURE_HOME=str(home),
        CLOSURE_M3="1",
        CLOSURE_M4="1",
        CLOSURE_ORIGIN=origin,
        CLOSURE_PYTHON=sys.executable,
    )
    server_env = env | dict(
        CLOSURE_URL=url, CLOSURE_M4_POLICY=str(policy_file), CLOSURE_M4_DEEPSEEK_FILE=str(key_path)
    )
    server = subprocess.Popen(
        [sys.executable, "-m", "closure", "serve"], cwd=ROOT, env=server_env, stdout=log, stderr=log
    )
    try:
        client = build_opener(ProxyHandler({}))
        for _ in range(180):
            check(server.poll() is None, "Controller failed")
            if (home / "control.sock").exists():
                try:
                    with client.open(origin, timeout=1) as response:
                        if response.status == 200:
                            break
                except OSError:
                    pass
            time.sleep(0.1)
        else:
            raise RuntimeError("Controller startup timeout")
        check(not any(collect(url).values()), "Expected a new database")
        browser_env = env | dict(CLOSURE_PUBLIC_RUN="deepseek-5", CLOSURE_EVIDENCE=str(attempt))
        return subprocess.call(
            ["./node_modules/.bin/playwright", "test", "--config", "live/playwright.config.ts"],
            cwd=ROOT / "web",
            env=browser_env,
            stdout=log,
            stderr=log,
            timeout=380,
        )
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--allow-deepseek-public-12-max-usd-0.10", action="store_true", dest="allow")
    args = parser.parse_args()
    if not args.allow:
        parser.error("Explicit provider, request count and dollar approval required")
    os.umask(0o077)
    check(not os.getenv("CI") and not git("status", "--porcelain"), "Requires a clean non-CI checkout")
    check((ROOT / "web/dist/index.html").exists(), "Build the browser client first")
    key_path = Path(os.environ["CLOSURE_M4_DEEPSEEK_FILE"]).expanduser().absolute()
    LEDGER.mkdir(mode=0o700, parents=True, exist_ok=True)
    check(
        LEDGER.resolve() == LEDGER
        and not LEDGER.stat().st_mode & 0o077
        and LEDGER.stat().st_uid == os.getuid(),
        "Private non-symlink counter directory required",
    )
    with (LEDGER / "run.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        policy_file, gate, before = setup(key_path)
        revision = git("rev-parse", "HEAD")
        print(f"DeepSeek public acceptance, prior attempts {before}/12, no retries", flush=True)
        with (
            private_pg() as pg,
            tempfile.TemporaryDirectory(prefix="closure-public-", dir="/tmp") as home,
        ):
            attempt = LEDGER / f"attempt-{before}-{time.time_ns()}"
            attempt.mkdir()
            print(f"Local evidence {attempt.name}", flush=True)
            try:
                with (attempt / "private.log").open("x") as log:
                    code = launch(pg.url, Path(home), attempt, policy_file, key_path, log)
            finally:
                after, amount = gate.counts()
                counts = dict(
                    before=before,
                    after=after,
                    committed_micro_usd=amount,
                    max_calls=12,
                    max_micro_usd=100000,
                )
                write(attempt / "counts.json", counts)
                print("Counted attempts", after, "reserved micro-USD", amount, flush=True)
                result = collect(pg.url)
                write(attempt / "ledger.json", result)
                print(
                    "Call states",
                    [(c["purpose"], c["state"], c["reason"]) for c in result["calls"]],
                    flush=True,
                )
            check(
                code == 0,
                "Browser assertions failed. Inspect the private local evidence before another attempt.",
            )
            videos = list((attempt / "local-playwright").rglob("*.webm"))
            check(len(videos) == 1 and videos[0].stat().st_size > 10000, "Missing continuous capture")
            entries = [json.loads(line) for line in gate.journal.read_text().splitlines()][before:]
            proof = read(attempt / "browser.json")
            verify(result, entries, proof)
            check(
                git("rev-parse", "HEAD") == revision and not git("status", "--porcelain"),
                "Source changed",
            )
            for p in (*attempt.glob("*.json"), attempt / "private.log"):
                check(
                    gate.credential().encode() not in p.read_bytes(),
                    "Credential found in private evidence",
                )
            write(
                attempt / "receipt.json",
                dict(
                    status="passed",
                    source=revision,
                    contract=VERSION,
                    policy=gate.revision,
                    counts=counts,
                    provider_pricing=POLICY,
                    **result,
                    verification=proof,
                ),
            )
            print("Verified T26 and T27 provider receipts, browser and independent accounting.")


if __name__ == "__main__":
    main()
