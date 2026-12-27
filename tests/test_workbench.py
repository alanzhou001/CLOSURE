"""T15. A real local service, two separately paired clients, HTTP worker and PostgreSQL."""

import hashlib
import json
import os
import select
import socket
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
from closure import backup, decision, delivery, verification
from closure.client import Client
from closure.contract import ROOT
from closure.core import uid
from closure.db import connect, migrate
from closure.kernel import Kernel, Settings
from closure.runner import perform

from tests.private_pg import private_pg

CSV = ROOT / "examples/m1-reproduction"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def wait_for_exit(proc, timeout):
    """Reap a stuck child before Popen.__exit__ can wait indefinitely."""
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise


@contextmanager
def server(env, command=None):
    with subprocess.Popen(command or [str(ROOT / "scripts/closure"), "serve"], env=env, cwd=ROOT) as proc:
        try:
            for i in range(200):
                if proc.poll() is not None:
                    raise RuntimeError("server failed")
                try:
                    if (
                        httpx.get(env["CLOSURE_ORIGIN"] + "/api/v1/snapshot", trust_env=False).status_code
                        == 400
                    ):
                        break
                except httpx.TransportError:
                    pass
                time.sleep(0.05)
            else:
                raise TimeoutError("server not ready")
            yield
        finally:
            proc.terminate()
            wait_for_exit(proc, 15)


@contextmanager
def clients(origin, with_browser):
    if not with_browser:
        c = Client(origin)

        def ui(action, **p):
            if action == "pair":
                c.pair(p["token"])
            if action in ("pause", "resume"):
                c.control(action == "pause")
            st = c.status()
            return dict(
                action=action, cursor=st["cursor"], version=st["version"], paused=st["data"]["paused"]
            )

        try:
            yield ui
        finally:
            c.close()
        return
    with subprocess.Popen(
        ["node", "tests/browser.mjs"], cwd=ROOT, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as proc:

        def browser(action, **p):
            proc.stdin.write(json.dumps(dict(action=action, origin=origin, **p)) + "\n")
            proc.stdin.flush()
            if not select.select([proc.stdout], [], [], 60)[0]:
                proc.terminate()
                raise TimeoutError(f"Browser did not answer {action} within 60 seconds")
            line = proc.stdout.readline()
            if not line:
                raise RuntimeError(f"Browser exited during {action}")
            data = json.loads(line)
            assert "error" not in data, data
            return data

        try:
            # Submit before Chrome starts, exercising cold-start stdin buffering.
            assert browser("ready") == {"action": "ready"}
            yield browser
        finally:
            proc.stdin.close()
            wait_for_exit(proc, 20)


def test_t15_reproduction(tmp_path):
    browser = os.getenv("CLOSURE_BROWSER") == "1"
    with tempfile.TemporaryDirectory(prefix="m1-", dir="/tmp") as directory, private_pg() as pg:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            origin = "http://127.0.0.1:" + str(sock.getsockname()[1])
        with clients(origin, browser) as ui:
            journey(Path(directory), pg, origin, ui, tmp_path, browser)


def journey(home, pg, origin, ui, tmp_path, browser):
    evidence = dict(browser=browser, checkpoints=[], controls=[], outputs=[], receipts=[], exports={})
    env = dict(
        PATH=os.environ["PATH"], HOME=os.environ["HOME"], CLOSURE_ORIGIN=origin, CLOSURE_HOME=str(home)
    )
    service_env = dict(env, CLOSURE_URL=pg.url)

    def cli(*args, material=None, raw=False):
        ps = subprocess.run(
            [str(ROOT / "scripts/closure"), *map(str, args)],
            env=env,
            cwd=ROOT,
            capture_output=True,
            input=(material + "\n").encode() if material else None,
            timeout=40,
        )
        assert ps.returncode == 0, (args[0], ps.stderr.decode()[:600])
        return ps.stdout if raw else json.loads(ps.stdout)

    def issue():
        return cli("issue", raw=True).decode().strip()

    def connect_workers():
        nonlocal worker, controller
        controller = Client(origin)
        controller.restore((home / "cli.session").read_text())
        worker = Client(origin, (home / ("worker-" + ids["worker"])).read_text())

    oracle = json.loads((CSV / "oracle.json").read_text())
    for ed in ("v1", "v2"):
        assert sha((CSV / (ed + ".csv")).read_bytes()) == oracle[ed]["input_sha256"]
        assert sha(oracle[ed]["B"].encode()) == oracle[ed]["B_sha256"]
    worker = controller = None

    def measure(label, settled, reserved, progress):
        a = controller.get("resources/budgets/" + ids["author_budget"])["data"]
        m = controller.get("resources/missions/" + ids["mission"])["data"]
        assert (a["settled"], a["reserved"], a["unsettled"], a["limit_amount"]) == (
            settled,
            reserved,
            0,
            10,
        )
        assert len(m["accepted_keys"]) == progress
        assert a == k.row("budgets", ids["author_budget"])["data"]
        assert len(k.rows("_charges")) == settled
        evidence["checkpoints"].append(
            dict(
                label=label,
                settled=settled,
                reserved=reserved,
                unsettled=0,
                available=10 - settled - reserved,
                progress=progress,
                cursor=controller.status()["cursor"],
            )
        )

    def propose(ed, item=None):
        path = CSV / (ed + ".csv")
        artifact = cli("artifact", "import", ids["project"], path)
        assert artifact["sha256"] == oracle[ed]["input_sha256"]
        return cli(
            "knowledge",
            "propose",
            ids["project"],
            path,
            artifact["id"],
            *(["--item", item] if item else []),
        )["resource"]["id"]

    def graph(previous=None):
        body = controller.graph(ids, item, previous)
        doc = tmp_path / "revision.json"
        doc.write_text(json.dumps(body))
        before = controller.status()
        assert cli("graph", "preview", doc)["valid"]
        assert controller.status() == before
        result = cli("graph", "commit", doc)
        assert k.row("graphs", ids["project"])["data"]["revision"] == (2 if previous else 1)
        assert (
            controller.http.post("commands", headers={"Idempotency-Key": uid()}, json=body).status_code
            == 409
        )
        return result["id_map"]

    def check():
        assert k.atomic(verification.autocheck) == 1

    def enqueue():
        assert len(k.atomic(decision.schedule)) == 1

    def work(edition, step, bad=False, drop=False):
        result = perform(k, worker, [ids["runtime"]], offset=int(bad), drop_finish=drop)
        assert result and result["receipt"]["status"] == "committed"
        assert len(result["outputs"]) == 1
        evidence["receipts"].append(result["receipt"])
        raw = cli("content", result["outputs"][0]["id"], raw=True)
        if step == "A":
            assert json.loads(raw) == (oracle["reject"][0] if bad else oracle[edition])["A"]
        else:
            assert raw == oracle[edition]["B"].encode()
        evidence["outputs"].append(dict(edition=edition, step=step, sha256=sha(raw), incorrect=bad))
        assert k.row("runs", result["run_id"])["data"]["state"] == "succeeded"
        assert k.rows("reviews")[-1]["data"]["status"] == "pending"

    def observe(action, paused, **p):
        state = ui(action, **p)
        ctl = cli("status")
        assert state["paused"] == ctl["data"]["paused"] == paused
        assert state["version"] == ctl["version"], (state, ctl)
        evidence["controls"].append(
            dict(browser=state, cli_version=ctl["version"], cli_cursor=ctl["cursor"])
        )

    with server(service_env):
        engine = connect(pg.url)
        k = Kernel(engine, Settings(home / "files", home / "receiver", origin=origin))
        material = issue()
        assert cli("pair", material=material)["cursor"] == 0
        ui("pair", token=issue())
        ids = cli("setup")
        assert len(k.rows("missions")) == len(k.rows("projects")) == 1
        cli("attach", ids["worker"])
        connect_workers()
        item = propose("v1")
        check()
        first = graph()
        measure("v1 graph", 0, 0, 0)
        enqueue()
        work("v1", "A", bad=True)
        check()
        assert k.rows("reviews")[-1]["data"]["status"] == "fail"
        measure("bad mean", 1, 0, 0)
        enqueue()
        work("v1", "A", drop=True)
        measure("receipt only", 2, 0, 0)
        check()
        enqueue()
        measure("B queued", 2, 1, 1)
        queued = k.rows("runs")[-1]["id"]
        observe("pause", True, settled=2, reserved=1, progress=1)
        worker.close()
        controller.close()
        engine.dispose()
    pg.restart()
    with server(service_env):
        connect_workers()
        measure("paused restart", 2, 1, 1)
        assert k.row("runs", queued)["data"]["state"] == "queued"
        assert (
            worker.http.post(
                "worker/claim",
                json=dict(runtime_ids=[ids["runtime"]]),
                headers={"Idempotency-Key": uid()},
            ).status_code
            == 409
        )
        cli("resume")
        observe("read", False)
        work("v1", "B")
        check()
        measure("v1 complete", 3, 0, 2)
        assert propose("v2", item) == item
        assert k.rows("missions")[0]["data"]["complete"]
        check()
        measure("v2 accepted", 3, 0, 0)
        assert all(k.row("tasks", i)["data"]["stale"] for i in first.values())
        graph(first)
        enqueue()
        work("v2", "A")
        check()
        measure("v2 A", 4, 0, 1)
        enqueue()
        work("v2", "B")
        check()
        measure("v2 complete", 5, 0, 2)
        cli("pause")
        observe("read", True)
        observe("resume", False)
        out = Path(os.getenv("CLOSURE_EVIDENCE", str(tmp_path)))
        out.mkdir(parents=True, exist_ok=True)
        observe("read", False, settled=5, reserved=0, progress=2, path=str(out / "workbench.png"))
        assert len(cli("inspect", "tasks")) == 4 and len(cli("inspect", "reviews")) == 5
        assert cli("approvals") == [] and cli("reconcile", "list")["effects"] == []
        dest = tmp_path / "export"
        cli("export", dest, ids["project"])
        manifest = json.loads((dest / "manifest.json").read_text())
        for name, meta in manifest["files"].items():
            assert sha((dest / name).read_bytes()) == meta["sha256"]
            evidence["exports"][name] = meta["rows"]
        assert manifest["as_of_cursor"] == controller.status()["cursor"]
        assert len(k.rows("_charges")) == len(k.rows("runs")) == 5

        def read_next(after):
            with controller.http.stream(
                "GET", "events", headers={"Last-Event-ID": str(after)}
            ) as response:
                response.raise_for_status()
                frames = response.iter_lines()
                seq = int(next(frames).split(": ")[1])
                event_type = next(frames).split(": ")[1]
                ev = json.loads(next(frames)[6:])
                assert ev["type"] == event_type and ev["seq"] == seq
                return ev

        cursor = controller.status()["cursor"]
        original = read_next(cursor - 2)
        resumed = read_next(original["seq"])
        assert resumed == read_next(cursor - 1) and resumed["seq"] == cursor
        k.atomic(lambda tx: delivery.trim(tx, window=1))
        # Even an incorrect 200 response keeps sending heartbeats indefinitely.
        # Inspect the HTTP status before attempting to consume the stream.
        with controller.http.stream(
            "GET", "events", headers={"Last-Event-ID": str(cursor - 2)}
        ) as response:
            assert response.status_code == 410
        assert controller.status()["cursor"] == cursor == len(k.events(cursor - 1)) + cursor - 1
        assert len(k.rows("_charges")) == 5
        evidence["stream"] = [original["seq"], resumed["seq"], 410, cursor]
        assert k.atomic(delivery.flush) > 0
        saved = tmp_path / "checkpoint"
        cli("backup", saved)
        with private_pg() as read_pg:
            dest = connect(read_pg.url)
            migrate(dest)
            info = backup.readback(saved, dest, tmp_path / "restored")
            evidence["backup"] = dict(files=len(info["files"]), cursor=info["cursor"])
            with engine.connect() as c, dest.connect() as d:
                for table in ("events", "outbox", "consumer_receipts", "effect_attempts", "commands"):
                    assert (
                        c.exec_driver_sql("SELECT * FROM " + table + " ORDER BY 1,2").all()
                        == d.exec_driver_sql("SELECT * FROM " + table + " ORDER BY 1,2").all()
                    )
                assert d.exec_driver_sql("SELECT count(*) FROM tokens").scalar_one() == 0
            dest.dispose()
        worker.close()
        controller.close()
        engine.dispose()
        (out / "reproduction.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n")


def test_t15_gateway_crash_receipt_survives_separate_service_and_pg_restart(tmp_path):
    from datetime import timedelta

    from closure import effects, execution
    from closure.core import DomainError, parse
    from closure.simulator import Receiver

    from .test_runtime_effects import approve, gateway_claim, prepare, reconcile
    from .test_runtime_transactions import calls

    with private_pg() as pg, tempfile.TemporaryDirectory(prefix="m1-", dir="/tmp") as path:
        home = Path(path)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            origin = "http://127.0.0.1:" + str(sock.getsockname()[1])
        env = dict(
            PATH=os.environ["PATH"],
            HOME=os.environ["HOME"],
            CLOSURE_ORIGIN=origin,
            CLOSURE_HOME=str(home),
            CLOSURE_URL=pg.url,
        )
        settings = Settings(home / "files", home / "receiver", origin=origin)
        receiver = Receiver(settings.receiver)
        with server(env):
            k = Kernel(connect(pg.url), settings)
            w, gateway, _ = prepare(k)
            client = Client(origin, w.worker_token)
            assert len(w.schedule()) == 1
            proposal = perform(k, client, [w.runtime])
            assert k.row("runs", proposal["run_id"])["data"]["state"] == "yielded"
            [approval] = k.rows("approvals")
            approve(k, approval)
            rid = gateway_claim(k, w, gateway)
            with pytest.raises(ConnectionError):
                effects.dispatch(k, rid, fault="crash_after_receive")
            intent = approval["data"]["intent_id"]
            assert len(receiver.receipts(intent)) == 1
            client.close()
            k.engine.dispose()
        pg.restart()
        with server(env):
            k = Kernel(connect(pg.url), settings)
            w.kernel = k
            expiry = parse(k.row("runs", rid)["data"]["lease_until"])
            settings.clock = lambda: expiry + timedelta(seconds=1)
            k.atomic(execution.sweep)
            assert k.row("runs", rid)["data"]["state"] == "unknown"
            assert not w.schedule()
            for event in k.events():
                for _ in range(2):
                    k.atomic(lambda tx: delivery.consume(tx, event))
            with pytest.raises(DomainError):
                effects.dispatch(k, rid)
            [proof] = receiver.receipts(intent)
            reconcile(k, rid, proof)
            assert calls(k)["unsettled"] == 1
            [reservation] = [x for x in k.rows("reservations") if x["data"]["run_id"] == rid]
            k.command(
                "budget.reconcile",
                dict(
                    reservation_id=reservation["id"],
                    detail_id=reservation["data"]["details"][0]["id"],
                    unit="calls",
                    outcome="actual",
                    amount=1,
                    evidence=[proof],
                    reason="one copy",
                ),
                reservation["version"],
            )
            settings.clock = Settings(home / "files", home / "receiver").clock
            [resumed] = w.schedule()
            assert resumed["data"]["segment_kind"] == "resume"
            client = Client(origin, w.worker_token)
            perform(k, client, [w.runtime])
            assert k.atomic(verification.autocheck) == 1
            assert k.rows("tasks")[0]["data"]["state"] == "succeeded"
            assert len({r["data"]["execution_round_id"] for r in k.rows("runs")}) == 1
            assert len(k.rows("runs")) == calls(k)["settled"] == 3
            assert len(receiver.receipts(intent)) == 1 and calls(k)["unsettled"] == 0
            client.close()
            k.engine.dispose()


def test_t21_registered_bound_and_expired_workers(kernel):
    from datetime import timedelta
    from closure import operations, presets, schedule, views

    kernel.atomic(schedule.activate)
    now = kernel.settings.clock()
    ids = presets.provision(kernel.command, now)
    worker_id = presets.register(kernel.command, ids["project"], ids["runtime"], now)

    def check(expected):
        actor = kernel.authenticate(kernel.pair(kernel.pairing()))
        metrics = kernel.atomic(lambda tx: operations.admin(tx, {"action": "m3-status"}), actor)[
            "metrics"
        ]
        health = kernel.atomic(
            lambda tx: next(r for r in views.diagnostics(tx) if r["kind"] == "health"), actor
        )
        assert metrics["workers"] == 1
        assert metrics["ready_workers"] == health["data"]["worker_count"] == expected

    check(0)
    kernel.bootstrap(worker_id)
    check(1)
    kernel.settings.clock = lambda: now + timedelta(days=14)
    check(0)


@pytest.mark.parametrize("m3", [False, True])
def test_t15_t21_local_launcher_demo_and_paused_restart(m3):
    import sys
    from tests.private_pg import _pg_bin

    with tempfile.TemporaryDirectory(prefix="closure-dev-", dir="/tmp") as home:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            origin = "http://127.0.0.1:" + str(sock.getsockname()[1])
        env = dict(
            PATH=os.environ["PATH"],
            HOME=os.environ["HOME"],
            CLOSURE_ORIGIN=origin,
            CLOSURE_HOME=home,
            CLOSURE_PG_BINDIR=str(_pg_bin()),
            CLOSURE_M3="1" if m3 else "0",
            PYTHONPATH="backend:.",
        )

        def cli(*args, material=None):
            return subprocess.check_output(
                [str(ROOT / "scripts/closure"), *args], input=material, timeout=60, env=env, cwd=ROOT
            )

        for turn in range(2):
            with server(env, [sys.executable, "scripts/local.py"]):
                if turn == 0:
                    assert not json.loads(cli("pair", material=cli("issue")))["data"]["paused"]
                    result = json.loads(cli("demo"))
                    assert result["mission"]["data"]["complete"]
                    assert result["budget"]["data"]["settled"] == 2
                    if m3:
                        status = json.loads(cli("m3-status"))
                        assert status["policy"] == "v1"
                        assert status["metrics"]["workers"] == status["metrics"]["ready_workers"] == 1
                        assert json.loads(cli("policy", "v2")) == "v2"
                        assert len(json.loads(cli("replay", "v2"))["rows"]) >= 2
                        assert json.loads(cli("policy", "v1")) == "v1"
                    version = json.loads(cli("pause"))["version"]
                else:
                    state = json.loads(cli("status"))
                    assert state["data"]["paused"] and state["version"] == version
                    assert len(json.loads(cli("inspect", "runs"))) == 2
                    if m3:
                        metrics = json.loads(cli("m3-status"))["metrics"]
                        assert metrics["paused"] and metrics["workers"] == metrics["ready_workers"] == 1
            if m3:
                stages = [
                    json.loads(row)["stage"]
                    for row in (Path(home) / "health.jsonl").read_text().splitlines()
                ]
                assert stages.index("worker_claim") > stages.index("scheduler_checked")
                assert stages[:5] == [
                    "database_ready",
                    "migration_complete",
                    "api_ready",
                    "scheduler_checked",
                    "poll_ready",
                ]
            assert not (Path(home) / "development-pg" / "postmaster.pid").exists()
