"""T02/T03/T09/T11/T15. Security and concurrency boundaries across modules."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event

import pytest
from closure import budget, delivery, verification
from closure.api import create_app
from closure.contract import ROOT
from closure.core import parse, ref, uid
from fastapi.testclient import TestClient

from tests.support import task, world
from tests.test_api import pair, write
from tests.test_domain_transactions import deliver


def worker_client(k, token):
    return TestClient(
        create_app(k),
        base_url=k.settings.origin + "/api/v1/",
        headers={"X-Closure-Contract": "1.5.0", "Authorization": "Bearer " + token},
    )


def worker_lease(k, w):
    wc = worker_client(k, w.worker_token)

    def post(path, body):
        return wc.post("worker/" + path, json=body, headers={"Idempotency-Key": uid()}).json()

    claim = post("claim", dict(runtime_ids=[w.runtime]))["lease"]
    exchange = post("exchange", dict(claim_id=claim["claim_id"]))
    rc = worker_client(k, exchange["run_token"])
    return wc, rc, rc.get("worker/lease").json()


def test_t02_mission_failpoint_and_replay(kernel):
    space = kernel.command("space.create", {"name": "testing"})["resource"]["id"]
    p = dict(
        space_id=space,
        objective="Independent",
        deadline=None,
        first_project=dict(name="first"),
        acceptance=[dict(key="alpha", text="One")],
    )

    def fail():
        raise RuntimeError("before first project")

    kernel.settings.hooks["before_first_project"] = fail
    key = uid()
    with pytest.raises(RuntimeError):
        kernel.command("mission.create", p, key=key)
    kernel.settings.hooks.clear()
    assert kernel.rows("missions") == kernel.rows("projects") == [] and len(kernel.events()) == 1
    result = kernel.command("mission.create", p, key=key)
    assert result["cursor"] == kernel.events()[-1]["seq"]
    assert {r["id"] for r in result["changed_refs"]} == {
        result["resource"]["id"],
        result["id_map"]["first_project"],
    }
    kernel.command(
        "mission.revise",
        dict(
            mission_id=result["resource"]["id"],
            objective="revised",
            reason="editing",
            deadline=None,
            acceptance=p["acceptance"],
        ),
        result["version"],
    )
    assert kernel.command("mission.create", p, key=key) == result


@pytest.mark.parametrize("rollback", [True, False])
def test_t03_commit_order_and_dedup(kernel, rollback):
    waiting, release, started = Event(), Event(), Event()

    def held():
        waiting.set()
        assert release.wait(6)
        if rollback:
            raise ValueError("first rolled back")

    def second():
        started.set()
        return kernel.command("space.create", dict(name="second"))

    kernel.settings.hooks["before_commit"] = held
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(kernel.command, "space.create", dict(name="first"))
        assert waiting.wait(5)
        kernel.settings.hooks.clear()
        next_one = pool.submit(second)
        assert started.wait(3)
        assert kernel.events() == [] and not next_one.done()
        release.set()
        if rollback:
            with pytest.raises(ValueError):
                first.result()
        else:
            assert first.result()["cursor"] == 1
        assert next_one.result()["cursor"] == (1 if rollback else 2)
    original = kernel.events()
    seen = []

    def project(tx, e):
        seen.append(e["seq"])

    assert kernel.atomic(lambda tx: delivery.flush(tx, project)) == len(original)
    for ev in original:
        assert not kernel.atomic(lambda tx: delivery.consume(tx, ev, apply=project))
    assert seen == list(range(1, len(original) + 1))
    assert kernel.events() == original
    out = pair(kernel).get("resources/outbox").json()["items"][0]
    assert out["data"]["pending"] == 0


def test_t03_delivery_backoff_has_bounded_failures(kernel):
    kernel.command("space.create", {"name": "x"})

    def fail(tx, e):
        raise OSError("sensitive context")

    now = kernel.settings.clock()
    for i in range(5):
        kernel.settings.clock = lambda: now
        assert kernel.atomic(lambda tx: delivery.flush(tx, fail)) == 1
        assert kernel.atomic(delivery.flush) == 0
        now += timedelta(seconds=60)
    out = pair(kernel).get("resources/outbox").json()["items"][0]["data"]
    assert out["failed"] == 1 and out["last_error"] == "DELIVERY_UNAVAILABLE"
    assert len(kernel.events()) == 1


@pytest.mark.parametrize("invalidate", ["lease", "revoke", "rotate", "scope", "worker"])
def test_t03_t09_old_run_write(kernel, invalidate):
    w = world(kernel)
    w.graph([task()])
    w.schedule()
    wc, rc, lease = worker_lease(kernel, w)
    assert rc.get("worker/messages").status_code == 200
    if invalidate == "lease":
        kernel.settings.clock = lambda: parse(lease["lease_until"]) + timedelta(seconds=1)
    elif invalidate == "worker":
        kernel.command(
            "worker.revoke",
            dict(worker_id=w.worker, reason="rotation"),
            kernel.row("workers", w.worker)["version"],
        )
    elif invalidate == "revoke":
        g = next(g for g in kernel.rows("grants") if "message.read" in g["data"]["actions"])
        kernel.command(
            "grant.configure",
            dict(grant_id=g["id"], action="revoke", reason="permission changed"),
            g["version"],
        )
    elif invalidate == "rotate":
        claim = kernel.row("runs", lease["run_id"])["meta"]["claim_id"]
        assert wc.post("worker/exchange", json=dict(claim_id=claim)).status_code == 200
    else:
        for state in ("paused", "active"):
            r = kernel.row("projects", w.project)
            kernel.command(
                "entity.state",
                dict(resource=dict(kind="project", id=w.project), state=state),
                r["version"],
            )
    recorded = kernel.events()
    for route in (
        "context/" + lease["snapshot_id"],
        "messages",
        "lease",
        "evidence/" + uid() + "?kind=artifact&version=1",
        "targets/team/" + uid(),
    ):
        r = rc.get("worker/" + route)
        assert r.status_code in (401, 403, 409), (route, r.text)
    samples = {
        e["name"]: e["data"]
        for e in json.loads((ROOT / "examples/schema-cases.json").read_text())
        if e["valid"]
    }

    def late(route, data):
        r = rc.post(route, json=data, headers={"Idempotency-Key": uid()})
        assert r.status_code in (401, 403, 409), (route, r.text)

    for path, d in [
        ("artifact", "ArtifactUpload"),
        ("effect", "Effect"),
        ("finish", "Finish"),
        ("heartbeat", "Heartbeat"),
    ]:
        late("worker/" + path, samples["type/" + d] | dict(run_id=lease["run_id"], fence=lease["fence"]))
    for cmd in (
        "agent.create",
        "graph.revise",
        "task.delegate",
        "knowledge.propose",
        "message.send",
        "team.create",
        "team.member",
    ):
        late("commands", samples["accept/" + cmd])
    assert kernel.events() == recorded and not kernel.rows("_charges") and not kernel.rows("_attempts")


def test_t11_t15_two_messages_delegation_with_lost_response(kernel):
    kernel.settings.global_slots = 1
    w = world(kernel)
    parent = task("P", assigned_agent_id=w.agent)
    p = w.graph([parent])["P"]
    w.schedule()
    wc, rc, lease = worker_lease(kernel, w)
    amount = [dict(unit="calls", amount=1)]
    create = write(
        rc, "agent.create", dict(project_id=w.project, spec=w.spec | {"name": "C"}, allocations=amount)
    )
    assert create.status_code == 200, create.text
    child = create.json()["resource"]["id"]
    for direct in [True, False]:
        key = uid()
        data = dict(
            project_id=w.project,
            recipient_id=child if direct else None,
            channel=None if direct else "lab",
            body="local text",
            refs=[ref(kernel.row("tasks", p))],
            reply_to=None,
        )
        receipt = write(rc, "message.send", data, key=key)
        assert receipt.status_code == 200, receipt.text
        assert write(rc, "message.send", data, key=key).json() == receipt.json()
    assert len(kernel.rows("messages")) == 2 and not kernel.rows("_charges")
    assert len(rc.get("worker/messages").json()["items"]) == 1
    charge = kernel.atomic(lambda tx: budget.begin(tx, lease["run_id"], "parent-call"))
    kernel.atomic(lambda tx: budget.settle(tx, charge, 1))
    body = dict(
        parent_task_id=p,
        base_revision=lease["graph_revision"],
        criteria_version=lease["criteria_version"],
        assignment=child,
        allocations=amount,
        reason="test",
        child_spec=task("C", assigned_agent_id=child),
        resume_spec=parent | dict(client_ref="resume", supersedes_id=p),
    )
    key = uid()
    version = kernel.row("tasks", p)["version"]
    write(rc, "task.delegate", body, version, key)
    read = wc.get("worker/receipts/" + key)
    assert read.status_code == 200 and set(read.json()) == {"command_id", "cursor", "status"}, read.text
    assert write(rc, "task.delegate", body, version, key).status_code in (401, 409)
    assert kernel.row("runs", lease["run_id"])["data"]["state"] == "yielded"
    assert len(w.schedule()) == 1
    wc, child_client, leased = worker_lease(kernel, w)
    first = child_client.get("worker/messages?limit=1").json()
    assert first["items"][0]["data"]["recipient_id"] == child and first["next_cursor"]
    second = child_client.get("worker/messages", params=dict(limit=1, cursor=first["next_cursor"])).json()
    assert second["items"][0]["data"]["channel"] == "lab" and second["next_cursor"] is None
    actor = kernel.authenticate(child_client.headers["Authorization"].split()[1])
    deliver(kernel, w, b"child", "text/plain", (leased, actor))
    assert kernel.atomic(verification.autocheck) == 1
    assert kernel.atomic(verification.autocheck) == 0
    assert len(w.schedule()) == 1 and not w.schedule()
    resumed = w.claim()
    assert resumed[0]["execution_round_id"] == lease["execution_round_id"] != leased["execution_round_id"]
    deliver(kernel, w, b"parent", "text/plain", resumed)
    assert kernel.atomic(verification.autocheck) == 1
    assert kernel.row("budgets", w.account)["data"]["settled"] == 3
    assert len(kernel.rows("delegations")) == 1 and len(kernel.rows("runs")) == 3
    assert "local text" not in json.dumps(kernel.events())


def test_t11_no_read_on_old_cursor(kernel):
    w = world(kernel)
    w.graph([task()])
    w.schedule()
    _, rc, _ = worker_lease(kernel, w)
    for _ in range(2):
        kernel.command(
            "message.send",
            dict(
                project_id=w.project,
                recipient_id=w.agent,
                channel=None,
                body="private",
                refs=[],
                reply_to=None,
            ),
        )
    cursor = rc.get("worker/messages?limit=1").json()["next_cursor"]
    assert cursor
    g = next(g for g in kernel.rows("grants") if "message.read" in g["data"]["actions"])
    kernel.command(
        "grant.configure", dict(grant_id=g["id"], action="revoke", reason="access"), g["version"]
    )
    assert rc.get("worker/messages", params=dict(limit=1, cursor=cursor)).status_code in (403, 409, 410)


def test_t14_real_1001_rows_same_cut_despite_concurrent_change(kernel):
    # The empty instance contributes system, outbox and health.
    for n in range(998):
        kernel.command("space.create", dict(name="s" + str(n)))
    ui = pair(kernel)
    page = ui.get("snapshot?limit=200").json()
    cutoff = page["as_of_cursor"]
    all_rows = list(page["resources"])
    old = next(r for r in kernel.rows("spaces")[-5:])
    with ThreadPoolExecutor(2) as pool:
        a = pool.submit(kernel.command, "space.create", dict(name="late"))
        b = pool.submit(
            kernel.command,
            "entity.state",
            dict(resource=dict(kind="space", id=old["id"]), state="archived"),
            old["version"],
        )
        new = a.result()["resource"]["id"]
        b.result()
    while page["next_cursor"]:
        assert page["coverage"] == "partial"
        page = ui.get(
            "snapshot", params=dict(limit=200, view_id=page["view_id"], cursor=page["next_cursor"])
        ).json()
        assert page["as_of_cursor"] == cutoff
        all_rows += page["resources"]
    assert page["coverage"] == "complete"
    assert len(all_rows) == len({(r["kind"], r["id"]) for r in all_rows}) == 1001
    assert new not in [r["id"] for r in all_rows]
    spaces = {r["id"]: r for r in all_rows if r["kind"] == "spaces"}
    assert spaces[old["id"]]["data"]["state"] == "active"
    events = kernel.events(cutoff)
    assert len(events) == 2
    for e in events + events:
        key = e["subject"]["id"]
        spaces[key] = ui.get("resources/spaces/" + key).json()
    assert spaces[old["id"]]["data"]["state"] == "archived"
    assert [(r["id"], r["data"]) for r in kernel.rows("spaces")] == [
        (i, r["data"]) for i, r in spaces.items()
    ]
    assert kernel.events(cutoff) == events
