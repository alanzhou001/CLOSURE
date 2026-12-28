"""T29. Isolated, opt-in planning test. Eight synthetic requests and no implicit retries.

Run with PYTHONPATH=backend:. after building the workbench. --offline uses fake credentials,
mock transport and a separate journal. No command changes an existing workbench's permissions.
"""

import argparse
import fcntl
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import ProxyHandler, build_opener

from closure import chat_gateway, model_access, planner_gateway, proposals
from closure.client import private_write
from closure.contract import ROOT, VERSION
from closure.core import digest, require
from closure.db import connect
from closure.providers import read_key

from scripts.m4_live import check, collect, git, read, write
from tests.private_pg import private_pg

LEDGER = ROOT / ".evidence/planning-live"
MODEL = model_access.CATALOG["deepseek-flash"]
MAX_CALLS, MAX_USD_MICRO = 16, 200000
SEQUENCE = ("probe", "coordinator", "coordinator", "coordinator", "agent", "agent", "space", "space")
QUESTION_AT = {1: 1, 2: 1, 3: 1, 4: 4, 5: 4, 6: 6, 7: 6}
GOAL = "请统计所附样本并给出可追溯短报告。统计口径待确认，请先问我。"
ANSWER = "对 x 列计算算术平均数，保留一位小数，同时报告样本数与和。"
COMMENT = "保留我修改的项目名，并在任务 B 中注明均值来自 A。"
NAME = "均值复核（修订）"
FILE = dict(name="sample.csv", text="x\n1\n2\n9\n")


def expected(previous):
    """Allow the fixed task and only the same isolated run's prior, accepted model text."""
    i = len(previous)
    require(i < len(SEQUENCE), "SCOPE_DENIED")
    messages = chat_gateway.PROBE
    if i:
        receiver = SEQUENCE[i]
        first = QUESTION_AT[i]
        question = None
        if first < i:
            question = planner_gateway.parse_response(previous[first]).get("question")
            require(question, "SCOPE_DENIED")
        prior = planner_gateway.parse_response(previous[2]) if i == 3 else None
        text = dict(
            contact=dict(name="青桐" if receiver == "coordinator" else "观澜", role="解答问题"),
            receiver=receiver,
            goal=GOAL,
            project_name=NAME if prior else "",
            question=question,
            clarification=ANSWER if question else "",
            feedback=COMMENT if prior else None,
            file=FILE,
            criteria=prior["criteria"] if prior else [],
            tasks=prior["tasks"] if prior else [],
            maximum=prior["limit"] if prior else 4,
            methods=["stats", "report", "text_stats", "checklist"],
        )
        messages = [
            dict(role="system", content=planner_gateway.PROMPT),
            dict(
                role="user",
                content=json.dumps(text, sort_keys=True, ensure_ascii=False, separators=(",", ":")),
            ),
        ]
    return chat_gateway.request(messages, model=MODEL.model, max_output=model_access.OUTPUT)


@dataclass(frozen=True)
class Trial:
    name: str
    ledger: Path
    purposes: tuple[str, ...]
    calls: int
    cost: int
    expected: Callable

    def mode(self, offline):
        return self.name + ("-offline" if offline else f"-deepseek-{len(self.purposes)}")

    @property
    def flag(self):
        return f"--allow-deepseek-public-{self.calls}-max-usd-{self.cost / 1000000:.2f}"


PLANNING = Trial(
    "planning",
    LEDGER,
    ("probe",) + ("planning",) * (len(SEQUENCE) - 1),
    MAX_CALLS,
    MAX_USD_MICRO,
    expected,
)


def journal(root, entry=None, *, trial=PLANNING):
    # One durable debit per attempted transport, shared across reruns, even on timeouts.
    with os.fdopen(
        model_access.private_file(root / "attempts.jsonl", os.O_APPEND | os.O_CREAT | os.O_RDWR), "a+"
    ) as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        items = [json.loads(line) for line in f]
        if entry:
            items.append(entry)
        require(
            all(r["provider"] == "deepseek" and r["ceiling_micro_usd"] == 5000 for r in items),
            "SCOPE_DENIED",
        )
        require(len({r["work"] for r in items}) == len(items), "IDEMPOTENCY_CONFLICT")
        require(
            len(items) <= trial.calls and sum(r["ceiling_micro_usd"] for r in items) <= trial.cost,
            "BUDGET_EXCEEDED",
        )
        if entry:
            f.write(json.dumps(entry) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return items


class Guard:
    def __init__(self, root, history, trial=PLANNING):
        self.trial = trial
        self.root = root
        self.history = history
        self.before = len(journal(root, trial=trial))

    def limits(self, p):
        require(
            p["max_calls"] <= self.trial.calls and p["max_micro_usd"] <= self.trial.cost,
            "BUDGET_EXCEEDED",
        )

    def check(self, payload):
        require(payload == self.trial.expected(self.history()), "SCOPE_DENIED")

    def admit(self, entry):
        previous = self.history()
        require(
            entry["request"] == digest(self.trial.expected(previous)) and entry["provider"] == "deepseek",
            "SCOPE_DENIED",
        )
        require(
            len(journal(self.root, trial=self.trial)) == self.before + len(previous), "BUDGET_EXCEEDED"
        )
        journal(self.root, entry, trial=self.trial)


def serve():
    import uvicorn
    from closure.api import create_app
    from closure.local import lifecycle
    from closure.service import open_kernel

    os.umask(0o077)
    test = os.environ["CLOSURE_PUBLIC_RUN"]
    from scripts.m4_conversation_live import CONVERSATION

    trial = CONVERSATION if test.startswith("conversation-") else PLANNING
    offline = test == trial.mode(True)
    root = Path(os.environ["CLOSURE_RUN_ROOT"])
    check(offline or (root == trial.ledger and test == trial.mode(False)), "Scope")
    kernel = open_kernel()

    def history():
        with kernel.engine.connect() as c:
            return (
                c.exec_driver_sql(
                    "SELECT meta->>'answer' FROM resources WHERE kind='turns' AND data->>'state'='completed' ORDER BY created_at,id"
                )
                .scalars()
                .all()
            )

    transport = None
    if offline:
        import httpx

        from tests.test_m4_connections import data, frames
        from tests.test_m4_planning import plan_answer

        async def synthetic(req):
            body = json.loads(req.content)
            messages = body["messages"]
            text = (
                "OK"
                if messages == chat_gateway.PROBE or (trial is CONVERSATION and len(history()) == 1)
                else json.dumps(plan_answer(json.loads(messages[1]["content"])), ensure_ascii=False)
            )
            return httpx.Response(
                200,
                content=data(
                    f | {"id": "synthetic-" + digest(body)} for f in frames(text, model=body["model"])
                ),
            )

        transport = httpx.MockTransport(synthetic)

    vault = model_access.Vault(
        kernel.settings.models.root, transport=transport, guard=Guard(root, history, trial)
    )
    private_write(
        vault.root / "linked.json", json.dumps({"deepseek.local": os.environ["CLOSURE_M4_DEEPSEEK_FILE"]})
    )
    kernel.settings.models = vault
    app = create_app(kernel)
    app.router.lifespan_context = lifecycle(kernel, trial is CONVERSATION)
    uvicorn.run(app, host="127.0.0.1", port=urlparse(kernel.settings.origin).port, access_log=False)


def launch(url, home, attempt, key_path, offline, log, trial):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{s.getsockname()[1]}"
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
        CLOSURE_ORIGIN=origin,
        CLOSURE_M3="1",
        CLOSURE_M4="1",
        CLOSURE_PYTHON=sys.executable,
        CLOSURE_PUBLIC_RUN=trial.mode(offline),
    )
    server_env = env | dict(
        CLOSURE_URL=url, CLOSURE_M4_DEEPSEEK_FILE=str(key_path), CLOSURE_RUN_ROOT=str(attempt.parent)
    )
    child = subprocess.Popen(
        [sys.executable, "-c", "from scripts.m4_planning_live import serve; serve()"],
        cwd=ROOT,
        env=server_env,
        stdout=log,
        stderr=log,
    )
    try:
        client = build_opener(ProxyHandler({}))
        for _ in range(200):
            check(child.poll() is None, "Controller failed")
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
        return subprocess.call(
            ["./node_modules/.bin/playwright", "test", "--config", "live/planning.config.ts"],
            cwd=ROOT / "web",
            env=env | dict(CLOSURE_EVIDENCE=str(attempt)),
            stdout=log,
            stderr=log,
            timeout=570,
        )
    finally:
        child.terminate()
        try:
            child.wait(timeout=12)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


def capture(url, trial=PLANNING):
    result = collect(url)
    engine = connect(url)
    try:
        with engine.connect() as c:
            kinds = ["intakes", "proposals", "turns"]
            if trial.name == "conversation":
                kinds.extend(["applications", "tasks", "graphs", "conversations", "runs"])
            for kind in kinds:
                rows = []
                for ident, version, data, meta in c.exec_driver_sql(
                    "SELECT id,version,data,meta FROM resources WHERE kind=%s ORDER BY created_at,id",
                    (kind,),
                ):
                    if kind == "turns":
                        meta = {
                            k: meta.get(k)
                            for k in ("answer", "scope_digest", "intake_version", "proposal_id")
                        }
                    elif kind not in ("intakes", "proposals"):
                        meta = {}
                    rows.append(dict(id=ident, version=version, data=data, meta=meta))
                result[kind] = rows
            result["execution"] = dict(
                c.exec_driver_sql(
                    "SELECT kind,count(*) FROM resources WHERE kind IN ('agents','projects','missions','runs','approvals','applications','tasks','effects','reservations') GROUP BY kind"
                ).all()
            )
    finally:
        engine.dispose()
    return result


def verify_calls(result, entries, trial):
    turns, calls = result["turns"], result["calls"]
    check(
        len(entries) == len(calls) == len(turns) == result["ledger_entries"] == len(trial.purposes),
        "Wrong call count",
    )
    check(
        len({c["receipt"] for c in calls if c["receipt"]}) == len(calls),
        "Duplicate or missing provider receipt",
    )
    previous = []
    for i, (c, entry, t) in enumerate(zip(calls, entries, turns, strict=True)):
        check(
            c["matched"]
            and c["state"] == "completed"
            and c["ledger"] == "confirmed"
            and t["data"]["dispatched"],
            "Unsettled attempt",
        )
        check(c["limit"] == trial.calls and c["limit_micro_usd"] == trial.cost, "Wrong allowance")
        check(
            c["purpose"] == trial.purposes[i]
            and c["provider"] == MODEL.provider
            and c["reported_model"] == c["model"] == MODEL.model
            and c["declared_version"] == MODEL.declared_version,
            "Wrong model",
        )
        check(
            c["work"] == digest(t["id"])
            and c["request"] == digest(trial.expected(previous))
            and all(
                c[k] == entry[k]
                for k in ("provider", "request", "work", "ceiling_micro_usd", "connection")
            ),
            "Journal mismatch",
        )
        check(
            c["actual_micro_usd"] is None
            and all(type(c[k]) is int and c[k] > 0 for k in ("input_tokens", "output_tokens")),
            "Usage mismatch",
        )
        c["peak_bound_micro_usd"] = (
            c["input_tokens"] * MODEL.input_price + c["output_tokens"] * MODEL.output_price + 999999
        ) // 1000000
        check(c["peak_bound_micro_usd"] <= c["ceiling_micro_usd"] == 5000, "Bound exceeded")
        previous.append(t["meta"]["answer"])
    return sum(c["peak_bound_micro_usd"] for c in calls)


def verify(result, entries, proof, offline):
    turns, calls, plans, briefs = (result[k] for k in ("turns", "calls", "proposals", "intakes"))
    check(
        proof
        == dict(
            status="passed",
            transport="mock" if offline else "deepseek",
            plans=4,
            clarifications=3,
            planningCalls=7,
            probes=1,
            executionCalls=0,
            changedName=True,
            commentRetained=True,
            history=True,
        ),
        "UI mismatch",
    )
    check(
        len(entries) == len(calls) == len(turns) == result["ledger_entries"] == len(SEQUENCE),
        "Wrong call count",
    )
    check(
        len(plans) == 4
        and len(briefs) == 3
        and result["connections"] == 1
        and not result["threads"]
        and not result["projects"]
        and not result["execution"],
        "Scope or execution mismatch",
    )
    total = verify_calls(result, entries, PLANNING)
    for i, t in enumerate(turns):
        if not i:
            continue
        brief = briefs[[1, 4, 6].index(QUESTION_AT[i])]
        check(
            brief["id"] == t["data"]["intake_id"]
            and brief["data"]["receiver"] == SEQUENCE[i]
            and brief["data"]["state"] == "review"
            and t["meta"]["scope_digest"],
            "Contact mismatch",
        )
        history = brief["meta"]["history"]
        original = history[0]["draft"]
        check(
            original["goal"] == GOAL
            and not original["clarification"]
            and not original["tasks"]
            and all(h["digest"] == digest(h["draft"]) for h in history),
            "Missing draft",
        )
        answer = planner_gateway.parse_response(t["meta"]["answer"])
        if i == QUESTION_AT[i]:
            check(
                answer.get("question")
                and not t["meta"]["proposal_id"]
                and any(
                    k in answer["question"]
                    for k in ("口径", "指标", "统计", "计算", "均值", "列", "精度")
                ),
                "Expected clarification first",
            )
        else:
            plan = plans[[2, 3, 5, 7].index(i)]
            d, m = plan["data"], plan["meta"]
            check(
                plan["id"] == t["meta"]["proposal_id"]
                and t["id"] == d["turn_id"]
                and brief["id"] == d["intake_id"]
                and d["digest"] == proposals.signature(d, m)
                and d["baseline"] == digest(m["baseline"]),
                "Broken linkage",
            )
            check(
                d["state"] == ("returned" if i == 2 else "pending")
                and d["number"] == (2 if i == 3 else 1),
                "Unexpected decision",
            )
            check(
                any(
                    not r["eligible"] and r["name"] == "external" and r["reason"] for r in m["candidates"]
                ),
                "Missing exclusions",
            )
            doc = m["draft"]
            check(
                doc["clarification"] == ANSWER
                and doc["criteria"] == answer["criteria"]
                and {c["key"]: c["text"] for c in doc["criteria"]}
                == {"C1": "计算正确", "C2": "报告可追溯"}
                and 2 <= doc["limit"] <= 4
                and [(t["key"], t["method"], t["depends_on"], t["covers"]) for t in doc["tasks"]]
                == [("A", "stats", [], ["C1"]), ("B", "report", ["A"], ["C2"])],
                "Plan or mapping mismatch",
            )
            if i == 3:
                returned = plans[0]["meta"]["returned"]
                check(
                    returned["draft"]["project_name"] == doc["project_name"] == NAME
                    and m["comment"] == returned["comment"] == COMMENT
                    and "/project_name" in m["diff"],
                    "Lost owner edits",
                )
    return total


def reserve_run(root, trial=PLANNING):
    entries = journal(root, trial=trial)
    before = len(entries)
    for attempt in root.glob("attempt-*"):
        check((attempt / "counts.json").is_file(), "Reconcile interrupted run first")
        prior = read(attempt / "counts.json")
        check(
            prior["after"] <= before and digest(entries[: prior["after"]]) == prior["journal"],
            "Journal was reset or changed",
        )
    check(
        before + len(trial.purposes) <= trial.calls
        and (before + len(trial.purposes)) * MODEL.ceiling_micro_usd <= trial.cost,
        "Insufficient remaining approval for a complete run",
    )
    return before


def main(trial=PLANNING, verifier=verify):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--offline", action="store_true")
    modes.add_argument(trial.flag, action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    revision = git("rev-parse", "HEAD")
    check((ROOT / "web/dist/index.html").exists(), "Build the browser first")
    if not args.offline:
        check(not os.getenv("CI") and not git("status", "--porcelain"), "Requires clean non-CI checkout")
    check(
        MODEL.endpoint == "https://api.deepseek.com/chat/completions"
        and MODEL.provider == "deepseek"
        and MODEL.ceiling_micro_usd == 5000,
        "Provider not approved",
    )
    root = trial.ledger if not args.offline else ROOT / ".evidence" / f"{trial.name}-dry-{time.time_ns()}"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    check(
        root.resolve() == root and root.stat().st_uid == os.getuid() and not root.stat().st_mode & 0o077,
        "Private directory required",
    )
    with os.fdopen(
        model_access.private_file(root / "run.lock", os.O_APPEND | os.O_CREAT | os.O_RDWR), "a+"
    ) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        before = reserve_run(root, trial)
        print(
            "Local simulation" if args.offline else "DeepSeek public trial",
            "prior attempts",
            before,
            flush=True,
        )
        with private_pg() as pg, tempfile.TemporaryDirectory(prefix="closure-plan-", dir="/tmp") as temp:
            home = Path(temp)
            if args.offline:
                key = home / "synthetic.env"
                private_write(key, "DEEPSEEK_API_KEY=synthetic-local-only-fixture")
            else:
                key = Path(os.environ["CLOSURE_M4_DEEPSEEK_FILE"]).expanduser().absolute()
            read_key(key, "DEEPSEEK_API_KEY")
            attempt = root / f"attempt-{before}-{time.time_ns()}"
            attempt.mkdir()
            print("Local evidence", root.name, attempt.name, flush=True)
            try:
                with (attempt / "private.log").open("x") as log:
                    code = launch(pg.url, home, attempt, key, args.offline, log, trial)
            finally:
                entries = journal(root, trial=trial)
                counts = dict(
                    before=before,
                    after=len(entries),
                    journal=digest(entries),
                    max_calls=trial.calls,
                    max_micro_usd=trial.cost,
                    committed_micro_usd=sum(e["ceiling_micro_usd"] for e in entries),
                )
                write(attempt / "counts.json", counts)
                print(
                    "Cumulative attempts",
                    counts["after"],
                    "reserved micro-USD",
                    counts["committed_micro_usd"],
                    flush=True,
                )
                result = capture(pg.url, trial)
                write(attempt / "ledger.json", result)
                print(
                    "States",
                    [(c["purpose"], c["state"], c["reason"]) for c in result["calls"]],
                    flush=True,
                )
            check(code == 0, "Browser assertions failed. Inspect local evidence before any new attempt.")
            videos = list((attempt / "local-playwright").rglob("*.webm"))
            check(len(videos) == 1 and videos[0].stat().st_size > 10000, "Missing continuous recording")
            proof = read(attempt / "browser-ui.json")
            total = verifier(result, entries[before:], proof, args.offline)
            usage_path = home / "model-keys/usage.jsonl"
            check(
                [json.loads(line) for line in usage_path.read_text().splitlines()] == entries[before:],
                "Vault journal mismatch",
            )
            check(
                args.offline
                or (git("rev-parse", "HEAD") == revision and not git("status", "--porcelain")),
                "Version changed",
            )
            for p in (*attempt.glob("*.json"), attempt / "private.log"):
                check(
                    read_key(key, "DEEPSEEK_API_KEY").encode() not in p.read_bytes(),
                    "Unexpected credential",
                )
            write(
                attempt / "receipt.json",
                dict(
                    status="passed",
                    source=revision,
                    contract=VERSION,
                    counts=counts,
                    card=asdict(MODEL),
                    verification=proof,
                    estimated_upper_micro_usd=total,
                    **result,
                ),
            )
            print(
                f"Verified {trial.name}. Token-based upper estimate, micro-USD",
                total if not args.offline else "simulated",
            )


if __name__ == "__main__":
    main()
