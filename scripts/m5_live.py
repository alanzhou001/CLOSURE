"""Disposable, opt-in T31–T41 workbench runner. Never attach to a daily instance."""

import argparse
from collections import defaultdict
from contextlib import contextmanager, nullcontext
import fcntl
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlparse
from urllib.request import ProxyHandler, build_opener

from closure import model_access, crew_tools, planner_gateway, chat_gateway
from closure.client import private_write
from closure.contract import ROOT, VERSION
from closure.core import digest, uid
from closure.db import connect
from closure.knowledge import read_file
from closure.providers import read_key
from scripts.m4_live import check, collect, git, read, write
from scripts.m5_guard import LEDGER, Guard, card, generate, journal, totals, upper_total, CAP, LIMIT
from scripts.m5_series import Series, SERIES
from tests.private_pg import private_pg

UI = ("coordinator", "space", "agent", "manual", "single", "changed")
SCOPE = "--allow-isolated-public-each-100-max-usd-0.80"


def simulated():
    import httpx
    from tests.test_m4_connections import frames, data

    async def respond(request):
        body = json.loads(request.content)
        messages = body["messages"]
        first = messages[0]["content"]
        from closure import engineering

        if first in (engineering.PATCH, engineering.REVIEW):
            from tests.test_engineering import case

            packet = crew_tools.unpack(messages[-1]["content"])
            if packet["source"] != case()["source"]:
                raise ValueError("Offline engineering supports only the bundled fixture")
            answer = (
                dict(source="def scale(x):\n    return x * 2\n", reason="仅用于离线协议自检")
                if first == engineering.PATCH
                else dict(verdict="approve", patch=packet["patch"], reason="仅用于离线评审自检")
            )
            result = crew_tools.compact(answer)
        elif first == planner_gateway.WORK_PROMPT:
            goal = crew_tools.unpack(messages[-1]["content"])
            doc = dict(
                kind="proposal",
                project_name=goal["project_name"],
                limit=goal["maximum"],
                note="离线核对",
                tasks=[],
                criteria=[],
            )
            for i, method in enumerate(["compare", "synthesis"]):
                c = "C" + str(i + 1)
                doc["criteria"].append(dict(key=c, text=crew_tools.METHODS[method]))
                doc["tasks"].append(
                    dict(
                        key="AB"[i],
                        objective=goal["goal"],
                        method=method,
                        executor="assigned",
                        depends_on=["A"] if i else [],
                        covers=[c],
                    )
                )
            result = crew_tools.compact(doc)
        elif messages == chat_gateway.PROBE or first.startswith("Role: "):
            result = "OK" if len(messages) < 6 else messages[3]["content"].split("改为 ")[1].split()[0]
        else:
            packet = crew_tools.unpack(messages[-1]["content"])
            if "allowed" in packet:
                result = crew_tools.compact(packet["allowed"])
            else:
                from tests.test_teamwork import offline_observations

                result = crew_tools.compact(
                    dict(
                        value=packet["value"],
                        receipt=packet["receipt"],
                        finding="已核对 " + packet["value"] + "。" + packet["feedback"],
                        **offline_observations(packet),
                    )
                )
        rid = "synthetic-" + uid()
        return httpx.Response(
            200, content=data(f | dict(id=rid) for f in frames(result, model=body["model"]))
        )

    return httpx.MockTransport(respond)


def serve():
    import uvicorn
    from closure.api import create_app
    from closure.local import lifecycle
    from closure.service import open_kernel

    os.umask(0o077)
    folder = Path(os.environ["CLOSURE_EVIDENCE"])
    trial = read(folder / "trial.json")
    offline = os.environ["CLOSURE_PUBLIC_RUN"] == "team-offline"
    check(
        offline or (folder.parent == LEDGER and os.environ["CLOSURE_PUBLIC_RUN"] == "team-guarded"),
        "scope",
    )
    k = open_kernel()
    if k.settings.engineering:
        trial["case"] = k.settings.engineering
    if trial.get("delegate"):
        k.settings.project_slots = k.settings.global_slots = 1
    if trial["route"] == "fault":
        original = crew_tools.artifact

        # Deliberately submit a wrong, structurally valid copy. The original
        # provider answer stays intact in its receipt and in the private trace.
        def inject(method, report, receipt, result):
            marker = folder / "fault.json"
            if method == "synthesis" and not marker.exists():
                altered = dict(report, value=str(int(report["value"]) + 1))
                write(marker, dict(original=digest(report), wrong=digest(altered), receipt=receipt))
                return original(method, altered, receipt, result)
            return original(method, report, receipt, result)

        crew_tools.artifact = inject

    def history():
        replies = defaultdict(list)
        with k.engine.connect() as db:
            for purpose, answer in db.exec_driver_sql(
                "SELECT data->>'purpose',meta->>'answer' FROM resources WHERE kind='turns' AND "
                "data->>'state'='completed' ORDER BY created_at,id"
            ):
                if answer:
                    replies[purpose].append(answer)
        return replies

    def outputs():
        with k.engine.connect() as db:
            hashes = (
                db.exec_driver_sql(
                    "SELECT a.data->>'sha256' FROM resources a JOIN resources r "
                    "ON a.data->>'run_id'=r.id WHERE a.kind='artifacts' AND r.kind='runs' AND "
                    "r.data->>'state'='succeeded' AND r.meta->>'method' IN ('compare','study','patch') "
                    "ORDER BY r.created_at,r.id"
                )
                .scalars()
                .all()
            )
        return [
            crew_tools.projection(crew_tools.unpack(read_file(k.settings.files, key).decode()))
            for key in hashes[-1:]
        ]

    vault = model_access.Vault(
        k.settings.models.root,
        transport=simulated() if offline else None,
        guard=Guard(folder.parent, folder.name, trial, history, outputs),
    )
    private_write(vault.root / "linked.json", os.environ["CLOSURE_TRIAL_LINKS"])
    k.settings.models = vault
    app = create_app(k)
    app.router.lifespan_context = lifecycle(k, True)
    uvicorn.run(app, host="127.0.0.1", port=urlparse(k.settings.origin).port, access_log=False)


@contextmanager
def controller(pg, home, path, offline, log, case=None, series=None, *, portfolio=False):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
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
        CLOSURE_PYTHON=sys.executable,
        CLOSURE_ORIGIN=origin,
        CLOSURE_M4="1",
        CLOSURE_M3="1",
        CLOSURE_EVIDENCE=str(path),
        CLOSURE_PUBLIC_RUN="team-offline" if offline else "team-guarded",
    )
    if portfolio:
        env["CLOSURE_PUBLIC_RUN"] = "m6-offline" if offline else "m6-guarded"
    links = {}
    for provider, key in model_access.PROVIDERS.items():
        if offline:
            source = home / (provider + ".env")
            private_write(source, key + "=synthetic-" + provider + "-fixture-credential")
        else:
            source = Path(os.environ["CLOSURE_" + provider.upper() + "_FILE"]).expanduser().absolute()
        read_key(source, key)
        links[provider + ".local"] = str(source)
    backend = env | dict(CLOSURE_URL=pg.url, CLOSURE_TRIAL_LINKS=json.dumps(links))
    if case:
        backend["CLOSURE_ENGINEERING_CASE"] = str(case)
    child = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "from scripts.m6_live import serve;serve()"
                if portfolio
                else "from scripts.m5_live import serve;serve()"
            ),
        ],
        cwd=ROOT,
        env=backend,
        stdout=log,
        stderr=log,
    )
    try:
        client = build_opener(ProxyHandler({}))
        for _ in range(220):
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
            raise RuntimeError("No controller")
        prior = collect(pg.url)
        if series and series.previous:
            check(prior == series.previous["usage"], "Workspace changed on restart")
        else:
            check(not any(prior.values()), "Expected empty instance")
        yield env
    finally:
        child.terminate()
        try:
            child.wait(timeout=12)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


def snapshot(pg, home, path, series=None, *, portfolio=False):
    result = collect(pg.url)
    engine = connect(pg.url)
    keep = {
        "runs": "method turn_ids ready_since started_at ended_at workspace tool_us queue_ms service_ms mcp host tool_digest signed_output parent_runs delegate_id runtime fingerprint tool_receipt events",
        "turns": "answer step input_price output_price",
        "applications": "mapping history inbox decisions work",
        "proposals": "draft baseline",
        "artifacts": "citation",
        "tasks": "accepted_run_id feedback_events feedback handoff_ids",
        "graphs": "",
        "identities": "",
        "reviews": "",
        "teams": "",
        "messages": "commit_seq work_key work_id task_id type",
        "delegations": "",
        "participations": "",
        "missions": "",
        "decisions": "dispatch_policy global_free project_free eligible_wait_seconds long_wait",
        "intakes": "",
        "connections": "",
        "projects": "",
        "agents": "",
        "materials": "",
        "snapshots": "manifest",
        "_check_reports": "",
    }
    if portfolio:
        keep.update(
            mandates="preferred",
            signals="cohort closed",
            _verification_jobs="",
            agent_specs="",
            grants="",
            model_accounts="",
        )
    resources = defaultdict(list)
    try:
        with engine.connect() as db:
            for kind, ident, version, data, meta in db.exec_driver_sql(
                "SELECT kind,id,version,data,meta FROM resources ORDER BY created_at,id"
            ):
                if kind not in keep:
                    continue
                item = dict(
                    id=str(ident),
                    version=version,
                    data=data,
                    meta={k: meta[k] for k in keep[kind].split() if k in meta},
                )
                if kind == "connections":
                    item["data"].pop("credential_ref", None)
                if kind == "artifacts":
                    item["body"] = read_file(home / "files", data["sha256"]).decode()
                resources[kind].append(item)
    finally:
        engine.dispose()
    if series:
        resources, result = series.capture(path, resources, result)
    write(path / "chain.json", resources)
    write(path / "usage.json", result)


def attempt(root, path, name, offline, case, series=None):
    rev = git("rev-parse", "HEAD")
    write(path / "build.json", dict(revision=rev, version=VERSION, offline=offline, scenario=name))
    trial = dict(
        route="manual" if name in ("single", "changed") else name,
        single=name == "single",
        redo=name == "coordinator",
        revoke=name == "manual",
        delegate=name == "delegation",
    )
    if name in ("engineering", "research"):
        from scripts.m5_cases import prepare_case

        trial.update(prepare_case(name, case))
    else:
        # A new candidate must not see a prior candidate's fixed inputs. Budgets
        # and the dispatch journal, in contrast, span all candidates.
        seed = root / f"samples-{rev}.json"
        if not seed.exists():
            write(seed, generate())
        trial["sample"] = read(seed)[{"changed": "c", "fault": "c", "delegation": "b"}.get(name, "a")]
    write(path / "trial.json", trial)
    with (
        nullcontext(series.pg) if series else private_pg() as pg,
        (
            nullcontext(series.home)
            if series
            else tempfile.TemporaryDirectory(prefix="team-", dir="/private/tmp")
        ) as tmp,
        (path / "runner.log").open("x") as log,
    ):
        home = Path(tmp)
        with controller(
            pg, home, path, offline, log, case if name == "engineering" else None, series
        ) as env:
            try:
                if name in UI:
                    code = subprocess.call(
                        ["./node_modules/.bin/playwright", "test", "--config", "live/team.config.ts"],
                        cwd=ROOT / "web",
                        env=env,
                        stdout=log,
                        stderr=log,
                        timeout=570,
                    )
                    check(code == 0 and (path / "t33-ui.json").exists(), "Owner walkthrough failed")
                else:
                    from scripts.m5_cases import run_case

                    run_case(env, path, trial, series.profile if series else None)
            finally:
                snapshot(pg, home, path, series)


def locked(root, name, offline, case, series=None):
    card()
    if not offline:
        check(
            (not case or case.is_relative_to(root / "inputs")),
            "Use the private, pre-reviewed input folder",
        )
        check(not os.getenv("CI") and not git("status", "--porcelain"), "Clean local revision required")
    before = journal(root)
    for previous in root.glob("attempt-*"):
        counts = read(previous / "counts.json")
        length = counts["after"]["attempts"]
        check(
            length <= len(before) and digest(before[:length]) == counts["prefix"], "Reconcile the ledger"
        )
    check(len(before) < CAP * 2 and upper_total(before) < LIMIT, "No approval remaining")
    path = root / ("attempt-" + name + "-" + str(time.time_ns()))
    path.mkdir(mode=0o700)
    start = time.monotonic()
    print(path.relative_to(ROOT), flush=True)
    success = False
    try:
        attempt(root, path, name, offline, case, series)
        success = True
    finally:
        after = journal(root)
        write(
            path / "counts.json",
            dict(
                before=totals(before),
                after=totals(after),
                prefix=digest(after),
                duration_ms=round(1000 * (time.monotonic() - start)),
                completed=success,
            ),
        )
        print(
            "simulated" if offline else "guarded",
            totals(after),
            "max micro-USD",
            upper_total(after),
            flush=True,
        )


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--offline", action="store_true")
    scope.add_argument(SCOPE, dest="live", action="store_true")
    parser.add_argument("scenario", choices=UI + (*SERIES, "fallback", "series"))
    parser.add_argument("--public-case", type=Path)
    parser.add_argument("--engineering-case", type=Path)
    args = parser.parse_args()
    check(
        bool(args.public_case) == (args.scenario in ("research", "engineering", "series"))
        and bool(args.engineering_case) == (args.scenario == "series"),
        "Missing or unexpected input",
    )
    root = LEDGER if args.live else ROOT / ".evidence/m5-rehearsal"
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    check(root.resolve() == root and root.stat().st_mode & 0o077 == 0, "Use a private evidence directory")
    with (root / "run.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.scenario != "series":
            locked(root, args.scenario, args.offline, args.public_case and args.public_case.resolve())
            return
        from scripts.m5_cases import prepare_case
        from scripts.verify_m5 import report

        inputs = dict(research=args.public_case.resolve(), engineering=args.engineering_case.resolve())
        for name, source in inputs.items():
            check(args.offline or source.is_relative_to(root / "inputs"), "Unreviewed case")
            prepare_case(name, source)
        rev = git("rev-parse", "HEAD")
        with private_pg() as pg, tempfile.TemporaryDirectory(prefix="series-", dir="/private/tmp") as tmp:
            series = Series(pg, Path(tmp))
            for name in SERIES:
                check(git("rev-parse", "HEAD") == rev, "Revision changed during series")
                locked(root, name, args.offline, inputs.get(name), series)
                report(root, args.offline, rev, partial=True)


if __name__ == "__main__":
    main()
