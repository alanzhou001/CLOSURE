from datetime import UTC, datetime, timedelta
from concurrent.futures import ThreadPoolExecutor
import pytest
from closure import policy, operations, delivery, schedule, local, healthlog
from closure.core import stamp, DomainError
from tests.test_m3_schedule import setup
from tests.test_m2_recovery import owner


def test_t22_offline_candidates(monkeypatch):
    f = policy.frame(
        [dict(exclusion_reasons=v) for v in ([], ["SCOPE_DENIED"], [])],
        [[2], [0], [1]],
        1,
        1,
        {"0": 5, "1": 0, "2": 10},
    )
    assert f["allowed"] == [2, 0]
    assert policy.choose(f, "v2") == (0, None)
    assert policy.choose(f, "v1") == (2, None)
    assert policy.choose(f, "v2", timeout=0) == (2, "TIMEOUT")
    for kind in ("global_free", "project_free"):
        assert policy.choose(f | {kind: 0}, "v2") == (None, "NO_CAPACITY")
    assert policy.choose(f | dict(ms={}), "v2") == (2, "MISSING_PREDICTION")
    for invalid in (-1, float("inf"), float("nan"), True):
        assert policy.choose(f | dict(ms={"2": invalid}), "v2") == (2, "INVALID_SCORE")
    monkeypatch.setattr(policy, "rank", lambda *_: 1)
    assert policy.replay([f], "v2")["rows"] == [dict(baseline=2, chosen=2, reason="ILLEGAL_CANDIDATE")]


def test_t22_history(kernel, monkeypatch):
    k = kernel
    w, start, p, key = setup(k)
    token, _ = owner(k)

    def request(action, version="v2"):
        return local.handle(
            k, dict(action=action, version=version, session=token, origin=k.settings.origin)
        )

    with pytest.raises(DomainError):
        k.atomic(lambda tx: policy.switch(tx, "v2"), k.owner)
    with pytest.raises(DomainError):
        request("policy", "v3")
    assert request("policy") == "v2"
    k.settings.clock = lambda: start + timedelta(minutes=1)
    assert k.atomic(schedule.fire) and len(w.schedule()) == 1
    before = k.rows("decisions")
    assert before[-1]["meta"]["routing"]["version"] == "v2"
    assert before[-1]["meta"]["routing"]["fallback"] is None
    assert request("policy", "v1") == "v1"
    assert before == k.rows("decisions")
    import socket

    monkeypatch.setattr(socket.socket, "connect", lambda *a: pytest.fail("network call"))
    snapshot = {
        kind: k.rows(kind)
        for kind in ("effects", "runs", "reservations", "_m2_calls", "_charges", "decisions")
    }
    result = request("replay")
    assert result["gateway"] == "disabled" and result["rows"][0]["reason"] == "MISSING_PREDICTION"
    assert w.agent not in str(result) and w.project not in str(result)
    assert snapshot == {kind: k.rows(kind) for kind in snapshot}


def test_t21_shadow(kernel):
    k = kernel
    w, start, p, key = setup(k)
    assert not k.atomic(operations.daily)
    assert not k.rows("_briefs")
    k.settings.clock = lambda: start + timedelta(minutes=1)
    from closure.simulator import Receiver

    receiver = Receiver(k.settings.receiver)
    before = receiver.records(None)
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda _: k.atomic(operations.daily), range(4)))
    [draft] = k.rows("_briefs")
    data = draft["data"]
    assert not data["send_enabled"] and data["mode"] == "shadow"
    states = {s["source"]: s["state"] for s in data["sources"]}
    assert states == {
        name: ("available" if name in ("projects", "risks") else "denied") for name in operations.SOURCES
    }
    assert receiver.records(None) == before == [] and not k.rows("effects") and not k.rows("_m2_calls")


def test_t21_disk_alert_threshold_and_recovery(kernel, monkeypatch):
    from types import SimpleNamespace
    from closure import views

    kernel.atomic(schedule.activate)
    token, actor = owner(kernel)
    request = dict(action="m3-status", session=token, origin=kernel.settings.origin)
    usage = SimpleNamespace(free=0)

    def disk_usage(path):
        assert path == kernel.settings.files
        return usage

    monkeypatch.setattr(operations, "disk_usage", disk_usage)
    monkeypatch.setattr(views, "disk_usage", disk_usage)
    threshold = 1024**3
    for free, low in ((threshold, False), (threshold - 1, True), (threshold + 1, False)):
        usage.free = free
        status = local.handle(kernel, request)
        [health] = kernel.atomic(lambda tx: views.rows(tx, "health", {}), actor)
        assert health["data"]["disk_free_bytes"] == free
        assert ("disk capacity low" in status["alerts"]) is low
        assert ("disk capacity low" in health["data"]["alerts"]) is low


def test_t21_controlled_sources():
    now = datetime.now(UTC)
    interval = [stamp(now - timedelta(hours=1)), stamp(now + timedelta(hours=1))]
    sample = dict(
        location="sample",
        reference="fixture",
        coverage=interval,
        source_at=interval[0],
        collected_at=stamp(now),
        zone="Asia/Shanghai",
        scope=["value"],
        fields={"value": 1},
        authorized_range=interval,
    )
    inputs = dict.fromkeys(operations.SOURCES, sample)
    assert all(
        x["state"] == "available" and x["origin"] == "fixture"
        for x in operations.build(now, inputs)["sources"]
    )
    inputs.update(
        mail=dict(sample, failed=True),
        health=dict(sample, scope=["other"]),
        weather=dict(sample, coverage=[interval[0], stamp(now)]),
        calendar=dict(sample, fields={}),
    )
    data = operations.build(now, inputs)
    rows = {s["source"]: s for s in data["sources"]}
    assert rows["mail"]["state"] == "failed" and rows["weather"]["state"] == "expired"
    assert rows["calendar"]["state"] == "empty" and rows["health"]["state"] == "invalid"
    assert "fields" not in rows["health"] and not data["send_enabled"]


def test_t21_dead_letter(kernel):
    k = kernel
    k.atomic(schedule.activate)
    token, actor = owner(k)
    start = datetime.now(UTC)

    def offline(*a):
        raise OSError()

    for n in range(6):
        k.settings.clock = lambda: start + timedelta(seconds=20 * n)
        assert bool(k.atomic(lambda tx: delivery.flush(tx, offline))) == (n < 5)
    [event] = k.atomic(lambda tx: operations.admin(tx, dict(action="m3-status")), actor)["failed"]
    assert not k.atomic(delivery.flush)
    assert k.atomic(lambda tx: delivery.retry(tx, event), actor)["state"] == "pending"
    with pytest.raises(DomainError):
        k.atomic(lambda tx: delivery.retry(tx, event), actor)
    assert k.atomic(delivery.flush) == 1
    assert not k.rows("effects") and not k.rows("_attempts")
    assert [healthlog.backoff(i) for i in range(7)] == [1, 2, 4, 8, 16, 30, 30]


def test_t20_t21_disabled_after_database_outage(tmp_path):
    import os, sys, json, time, socket, tempfile
    from pathlib import Path
    from closure.db import connect, migrate
    from closure.kernel import Kernel, Settings
    from tests.private_pg import private_pg
    from tests.test_workbench import server

    with private_pg() as pg, tempfile.TemporaryDirectory(dir="/tmp") as temp:
        engine = connect(pg.url)
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(migrate, [engine, engine]))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            origin = "http://127.0.0.1:" + str(sock.getsockname()[1])
        root = Path(temp) / "home"
        root.mkdir(mode=0o700)
        k = Kernel(engine, Settings(root / "files", root / "receiver", origin=origin))
        w, start, p, key = setup(k)
        k.command("schedule.state", dict(schedule_id=key, enabled=False, reason="shutdown"), 1)
        engine.dispose()
        env = dict(
            PATH=os.environ["PATH"],
            HOME=os.environ["HOME"],
            CLOSURE_M3="1",
            CLOSURE_URL=pg.url,
            CLOSURE_HOME=str(root),
            CLOSURE_ORIGIN=origin,
            PYTHONPATH="backend:.",
        )

        def wait(stage, count=1):
            for _ in range(150):
                path = root / "health.jsonl"
                if path.exists():
                    rows = [json.loads(line) for line in path.read_text().splitlines()]
                    if sum(r["stage"] == stage for r in rows) >= count:
                        return rows
                time.sleep(0.1)
            pytest.fail("missing " + stage)

        with server(env, [sys.executable, "-m", "closure", "serve", "--auto"]):
            wait("poll_ready")
            pg.stop()
            rows = wait("poll_backoff", 2)
            assert [r["delay"] for r in rows if r["stage"] == "poll_backoff"][:2] == [1, 2]
            pg.start()
            wait("poll_ready", 2)
            assert not k.row("schedules", key)["data"]["enabled"]
            assert not k.rows("occurrences")
        engine.dispose()


def test_t21_capture_and_rotation(tmp_path, monkeypatch):
    from scripts.m3_capture import automations

    configs = tmp_path / "a"
    configs.mkdir()
    path = configs / "automation.toml"
    path.write_text("private")
    before = automations(tmp_path)
    assert before["count"] == 1 and "private" not in str(before)
    path.write_text("altered")
    assert automations(tmp_path) != before
    root = tmp_path / "instance"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("CLOSURE_HOME", str(root))
    monkeypatch.setenv("CLOSURE_M3", "1")
    (root / "health.jsonl").write_bytes(b"x" * 262144)
    healthlog.mark("database_ready")
    assert (root / "health.jsonl.1").stat().st_size == 262144
    assert "database_ready" in (root / "health.jsonl").read_text()
