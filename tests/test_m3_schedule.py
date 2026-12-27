from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import pytest
from closure import schedule, verification
from closure.core import DomainError, stamp
from tests.support import world, task
from tests.test_domain_transactions import deliver


def accepted(k, w, name):
    ident = w.graph([task(name, assigned_agent_id=w.agent)])[name]
    deliver(k, w, "proof", "text/plain")
    k.atomic(lambda tx: verification.autocheck(tx, w.project))
    r = k.row("tasks", ident)
    assert r["data"]["state"] == "succeeded"
    return r


def setup(k, misfire="skip"):
    k.atomic(schedule.activate)
    w = world(k)
    r = accepted(k, w, "daily")
    now = datetime.now(UTC) + timedelta(days=1)
    start = now.replace(hour=1, minute=59, second=10, microsecond=0)
    k.settings.clock = lambda: start
    payload = dict(
        project_id=w.project,
        template_task_id=r["id"],
        template_version=r["version"],
        cron="* * * * *",
        timezone="Asia/Shanghai",
        misfire_policy=misfire,
        enabled=True,
    )
    key = k.command("schedule.create", payload)["resource"]["id"]
    return w, start, payload, key


@pytest.mark.parametrize("choice", ["skip", "coalesce"])
def test_t20_atomic_minute(kernel, choice):
    w, start, p, key = setup(kernel, choice)
    assert len(kernel.rows("runs")) == 1
    first = start.replace(second=0) + timedelta(minutes=1)
    assert kernel.row("schedules", key)["data"]["next_at"] == stamp(first)
    kernel.settings.clock = lambda: first + timedelta(minutes=2, seconds=20)

    def tick(_=None):
        return kernel.atomic(schedule.fire)

    kernel.settings.hooks["before_commit"] = lambda: (_ for _ in ()).throw(RuntimeError())
    with pytest.raises(RuntimeError):
        tick()
    kernel.settings.hooks.clear()
    assert not kernel.rows("occurrences") and len(kernel.rows("tasks")) == 1
    with ThreadPoolExecutor(4) as pool:
        assert sum(pool.map(tick, range(4))) == 1
    rows = sorted([x["data"] for x in kernel.rows("occurrences")], key=lambda x: x["scheduled_at"])
    assert [r["state"] for r in rows] == (
        ["skipped", "skipped", "queued"] if choice == "skip" else ["coalesced"]
    )
    assert rows[0]["scheduled_at"] == stamp(first)
    if choice == "coalesce":
        assert rows[0]["covered_until"] == stamp(first + timedelta(minutes=2))
    assert kernel.row("schedules", key)["data"]["next_at"] == stamp(first + timedelta(minutes=3))
    graph = kernel.row("graphs", w.project)["data"]
    assert len(graph["nodes"]) == 2 and not graph["edges"] and not graph["mappings"]
    assert len(kernel.rows("runs")) == 1
    deliver(kernel, w, "new", "text/plain")
    kernel.atomic(lambda tx: verification.autocheck(tx, w.project))
    assert kernel.row("tasks", rows[-1]["task_id"])["data"]["state"] == "succeeded"


def test_t20_calendar():
    def next_at(rule, at, zone="America/New_York"):
        return schedule.next_at(rule, zone, datetime.fromisoformat(at)).isoformat()

    assert next_at("30 2 * * *", "2026-03-08T05:00+00:00") == "2026-03-09T06:30:00+00:00"
    assert next_at("30 1 * * *", "2026-11-01T04:00+00:00") == "2026-11-01T05:30:00+00:00"
    assert next_at("30 1 * * *", "2026-11-01T05:30+00:00") == "2026-11-02T06:30:00+00:00"
    for expr in ["*/0 * * * *", "60 * * * *", "0 0 31 2 *", "0 25 * * *", "1-0 * * * *"]:
        with pytest.raises(DomainError):
            next_at(expr, "2026-03-08T05:00+00:00")


def test_t20_pause_revision(kernel):
    w, start, p, key = setup(kernel)
    kernel.command("system.pause", dict(paused=True, reason="pause"), kernel.rows("system")[0]["version"])
    kernel.settings.clock = lambda: start + timedelta(minutes=4)
    assert kernel.atomic(schedule.fire) == 0
    kernel.command(
        "system.pause", dict(paused=False, reason="resume"), kernel.rows("system")[0]["version"]
    )
    for state in [False, True]:
        kernel.command(
            "schedule.state",
            dict(schedule_id=key, enabled=state, reason="operator"),
            kernel.row("schedules", key)["version"],
        )
        assert not kernel.atomic(schedule.fire)
    with pytest.raises(DomainError):
        kernel.command("schedule.revise", dict(p, schedule_id=key), 1)
    kernel.command("schedule.revise", dict(p, schedule_id=key, cron="0 10 * * *"), 3)
    assert not kernel.rows("occurrences")
    assert kernel.row("schedules", key)["data"]["next_at"] == stamp(
        start.replace(hour=2, minute=0, second=0) + timedelta(days=1)
    )


def test_t20_busy_stale_and_overlap(kernel):
    k = kernel
    w, start, p, key = setup(k, "coalesce")
    k.settings.clock = lambda: start + timedelta(minutes=1)
    assert k.atomic(schedule.fire) == 1
    assert len(w.schedule()) == 1
    graph = k.row("graphs", w.project)
    water = k.row("schedules", key)
    k.settings.clock = lambda: start + timedelta(minutes=2)
    assert k.atomic(schedule.fire) == 0
    assert k.row("graphs", w.project) == graph and k.row("schedules", key) == water
    deliver(k, w, "work", "text/plain", w.claim())
    assert k.atomic(schedule.fire) == 0
    k.atomic(lambda tx: verification.autocheck(tx, w.project))
    k.command("schedule.create", p)
    k.settings.clock = lambda: start + timedelta(minutes=4)
    with ThreadPoolExecutor(3) as pool:
        assert sum(pool.map(lambda _: k.atomic(schedule.fire), range(3))) == 2
    assert len(k.rows("occurrences")) == 3
    assert len(k.row("graphs", w.project)["data"]["nodes"]) == 3

    def invalidate(tx):
        t = tx.get("tasks", p["template_task_id"])
        tx.touch(t)["data"]["stale"] = True

    k.atomic(invalidate)
    k.settings.clock = lambda: start + timedelta(minutes=5)
    assert not k.atomic(schedule.fire)
    assert not any(r["data"]["enabled"] for r in k.rows("schedules"))
    with pytest.raises(DomainError):
        k.command("schedule.create", p)


def test_t21_restore_watermarks(tmp_path):
    from closure import backup, recovery
    from closure.kernel import Kernel, Settings
    from tests.test_m2_recovery import database, pause, owner

    with database() as primary:
        k = Kernel(primary, Settings(tmp_path / "files", tmp_path / "receiver"))
        w, start, p, key = setup(k, "coalesce")
        _, actor = owner(k)
        pause(k, actor)
        snap = backup.save(k, actor, tmp_path / "snap", recovery=True)
        pin = backup.sha(snap / "manifest.json")
        pause(k, actor, False)
        k.settings.clock = lambda: start + timedelta(minutes=3)
        assert k.atomic(schedule.fire) == 1
        pause(k, actor)
        seal = tmp_path / "seal"
        stopped = recovery.isolate_source(k, actor, snap, pin, seal)
    with database() as target:
        backup.restore(snap, target, tmp_path / "restored", manifest_sha256=pin)
        k = Kernel(
            target,
            Settings(
                tmp_path / "restored", tmp_path / "receiver", clock=lambda: start + timedelta(minutes=5)
            ),
        )
        _, fresh = owner(k)
        report = recovery.compare(
            k, fresh, seal, stopped["seal_sha256"], recovery.status(k, fresh)["version"]
        )
        diff = report["calendar"]
        assert diff["snapshot"][key]["next_at"] != diff["stopped"][key]["next_at"]
        assert diff["quarantined"][0]["state"] == "coalesced"
        assert not k.row("schedules", key)["data"]["enabled"]
        assert not k.rows("occurrences") and len(k.rows("tasks")) == 1
        assert not k.atomic(schedule.fire)


def test_t20_real_input_upgrade_and_template_boundary(kernel):
    from tests.test_domain_transactions import accepted as knowledge

    k = kernel
    k.atomic(schedule.activate)
    w = world(k)
    item, ref = knowledge(k, w.project)
    ids = w.graph([task("base", assigned_agent_id=w.agent, required_inputs=[ref])])
    t = k.row("tasks", ids["base"])
    p = dict(
        project_id=w.project,
        template_task_id=t["id"],
        template_version=t["version"],
        cron="* * * * *",
        timezone="Asia/Shanghai",
        enabled=True,
        misfire_policy="skip",
    )
    with pytest.raises(DomainError):
        k.command("schedule.create", p)
    deliver(k, w, "ok", "text/plain")
    k.atomic(lambda tx: verification.autocheck(tx, w.project))
    p.update(template_version=k.row("tasks", t["id"])["version"])
    with pytest.raises(DomainError):
        k.command("schedule.create", dict(p, timezone="Asia/Unknown"))
    key = k.command("schedule.create", p)["resource"]["id"]
    knowledge(k, w.project, "v2", item)
    start = datetime.now(UTC) + timedelta(minutes=1)
    k.settings.clock = lambda: start
    assert k.atomic(schedule.fire) == 0
    assert not k.row("schedules", key)["data"]["enabled"]
    assert not k.rows("occurrences")
    with pytest.raises(DomainError):
        k.command(
            "schedule.state",
            dict(schedule_id=key, enabled=True, reason="stale"),
            k.row("schedules", key)["version"],
        )
