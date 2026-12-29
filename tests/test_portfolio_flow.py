"""T48. Concurrent study and code projects on one real Kernel. No paid calls."""

from datetime import timedelta
import json
import pytest
from closure import decision, engineering, goals, model_access, runner
from closure.core import DomainError, stamp, uid
from scripts.m6_cases import document, synthetic
from tests.portfolio_transport import host, simulate
from tests.test_m4_identity import identity
from tests.test_m4_dialogue import start
from tests.test_signals import consult, choose
from tests.test_teamwork import approve, decide, fixture, loopback, perform, propose, read


def prepare(k, tmp_path, mp, *, spawn=True):
    owner, _, people = fixture(k, tmp_path, mp, providers=(model_access.NANO, "deepseek-flash"))
    chief = identity(k, "CEO", True)
    route = k.row("identities", people[1])["data"]["primary_id"]
    k.command("identity.route", dict(identity_id=chief, primary_id=route, backup_id=None), 1, owner)
    secret = "NEVER-" + uid()
    thread = start(k, owner, chief)
    k.command("conversation.draft", thread | dict(text=secret, attachment=None), 1, owner)
    space = k.command("space.create", dict(name="复现与工具"), actor=owner)["resource"]["id"]
    k.command("space.contact", dict(space_id=space, identity_id=people[1]), 1, owner)
    requests = []
    k.settings.models.transport = simulate(requests)
    mp.setattr(engineering, "host", host)
    trial = synthetic()
    k.settings.engineering = trial["engineering"]["case"]
    until = k.atomic(lambda tx: stamp(tx.now + timedelta(hours=1)))
    apps = []
    for idx in (0, 1):
        doc = document(trial, people + [chief], until, space, idx, spawn=spawn)
        q = propose(k, owner, doc)
        aid = approve(k, owner, q)["resource"]["id"]
        apps.append(k.row("applications", aid)["data"])
    runner.tick(k)
    [s] = [s for s in k.rows("signals") if s["data"]["state"] == "open"]
    p = dict(
        identity_id=chief,
        signal_id=s["id"],
        connection_id=route,
        connection_version=k.row("connections", route)["version"],
        ceiling_micro_usd=5000,
    )
    return owner, people, apps, requests, secret, p


def release(k, a, apps, p, requests, private):
    assert k.settings.verification_slots == 1
    before = [k.rows(t) for t in ("projects", "tasks", "graphs", "mandates", "grants", "budgets")]
    version = k.row("signals", p["signal_id"])["version"]
    assert perform(k, consult(k, a, p))["state"] == "completed"
    [req] = requests
    packet = json.loads(req["messages"][1]["content"])
    assert {v["intake"][0] for v in packet["options"]} == {"space", "agent"}
    assert not any(s in str(req) for s in (private, "func.py", "scenario", "科研复现", "工程修复"))
    assert k.row("signals", p["signal_id"])["data"]["suggested_id"] == apps[1]["project_id"]
    choose(k, a, p)
    runner.tick(k)
    assert before == [k.rows(t) for t in ("projects", "tasks", "graphs", "mandates", "grants", "budgets")]
    assert not k.rows("runs")
    with pytest.raises(DomainError):
        choose(k, a, p, apps[0]["project_id"], version=version)
    choose(k, a, p, apps[1]["project_id"])
    [job] = k.atomic(decision.schedule)
    assert job["data"]["task_id"] == apps[1]["task_ids"][0]


@pytest.mark.parametrize("spawn", [False, True])
def test_t48_handoffs_review_queue_and_two_deliveries(kernel, tmp_path, monkeypatch, spawn):
    k = kernel
    a, people, apps, requests, private, p = prepare(k, tmp_path, monkeypatch, spawn=spawn)
    release(k, a, apps, p, requests, private)
    with loopback(k):
        runner.tick(k)
        runner.tick(k)
        if not spawn:
            waiting = [
                r for r in k.rows("_verification_jobs") if r["data"]["state"] in ("waiting", "assigned")
            ]
            assert {v["data"]["project_id"] for v in waiting} == {app["project_id"] for app in apps}
            runner.tick(k)
            assert (
                sum(
                    k.row("_verification_jobs", r["id"])["data"]["state"] in ("waiting", "assigned")
                    for r in waiting
                )
                == 1
            )
        runner.tick(k, True)
    assert len(requests) == 7 + int(spawn)
    assert all(private not in str(req) for req in requests)
    assert len(k.rows("delegations")) == int(spawn)
    assert [e["data"]["choice"] for e in k.rows("delegations")] == ["spawn"] * int(spawn)
    assert len(k.rows("reviews")) >= 4
    assert all(not g["data"]["stale"] for g in k.rows("tasks"))
    deliveries = [read(k, a, r["intake_id"])["delivery"] for r in apps]
    assert [d["state"] for d in deliveries] == ["submitted", "submitted"]
    for i, (app, d) in enumerate(zip(apps, deliveries, strict=True)):
        row = k.row("applications", d["application_id"])
        assert [x["identity_id"] for x in row["meta"]["work"]["assignments"]][0] == people[0]
        [packet] = row["meta"]["inbox"]
        assert all(
            packet[key] for key in ("received_at", "read_at", "accepted_at", "replied_at", "verified_at")
        )
        assert [packet["source_id"], packet["task_id"]] == app["task_ids"]
        first = json.loads(d["tasks"][0]["output"])["evidence"]
        if i:
            assert first["tests"]["holdout"]["passed"] == 1
        else:
            assert first["comparison"][0]["reproduced"] is False
        decide(k, a, d)
        assert k.row("applications", d["application_id"])["data"]["delivery_state"] == "accepted"
    assert all(
        k.atomic(lambda tx: goals.current_proof(tx, tx.get("tasks", r["id"]))) for r in k.rows("tasks")
    )


def persistent_reader(k, pid, person):
    from types import SimpleNamespace

    payload = dict(project_id=pid, identity_id=person)
    v = k.row("projects", pid)["version"]
    k.command("participation.reader", payload, v, preview=True)
    result = k.command("participation.reader", payload, v)
    seat = k.row("participations", result["resource"]["id"])
    agent = seat["data"]["agent_id"]
    grants = [g["data"] for g in k.rows("grants") if g["data"]["principal_id"] == agent]
    assert len(grants) == 1 and set(grants[0]["actions"]) == {
        "context.read",
        "knowledge.read",
        "artifact.read",
    }
    with pytest.raises(DomainError):
        k.command("participation.reader", payload, v)
    return SimpleNamespace(project=pid, agent=agent)


@pytest.mark.parametrize("change", ["revoke", "revise", "terminate"])
def test_t48_only_referenced_conclusions_change(kernel, tmp_path, monkeypatch, change):
    from tests.test_domain_transactions import accepted
    from tests.test_facets import grant, index, retrieve
    from tests.test_m4_conversation_projects import review, target
    from tests.test_teamwork import work

    k = kernel
    a, people, apps, requests, private, p = prepare(k, tmp_path, monkeypatch)
    release(k, a, apps, p, requests, private)
    with loopback(k):
        runner.tick(k, True)
    for r in apps:
        decide(k, a, read(k, a, r["intake_id"])["delivery"])
    runner.tick(k)
    first, second = apps
    persistent_reader(k, first["project_id"], people[0])
    reader = persistent_reader(k, second["project_id"], people[0])
    item, version = accepted(k, first["project_id"])
    f = index(k, version)
    share = grant(k, f, reader, people[0])
    snapshot = retrieve(k, reader, people[0])
    assert len(snapshot["data"]["hits"]) == 1
    doc = work(k, retries=0, retrieval_id=snapshot["id"], pool=people[:1], hold=change == "terminate")
    doc["tasks"][0].update(objective="验算", assignee_id=people[0])
    doc["tasks"] = doc["tasks"][:1]
    doc["criteria"] = doc["criteria"][:1]
    doc.update(
        space_id=second["space_id"],
        space_name="",
        project_name="工程修复",
        target=target(k, second["project_id"]),
    )
    thread = start(k, a, p["identity_id"])
    if change == "terminate":
        with pytest.raises(DomainError):
            review(k, a, thread, doc)
        row = k.row("mandates", second["project_id"])
        body = {key: row["data"][key] for key in ("project_id", "summary", "lead_id", "weight")}
        k.command("mandate.configure", body | dict(hold=True), row["version"], a)
        thread = start(k, a, p["identity_id"])
    q = review(k, a, thread, doc)
    app = approve(k, a, q)["resource"]["id"]
    affected = k.row("applications", app)["data"]["task_ids"][0]
    n = len(requests)
    with loopback(k):
        runner.tick(k, True)
    record = read(k, a, q["intake_id"])["delivery"]
    baseline = [(t, k.row("tasks", t)["data"]["state"]) for r in apps for t in r["task_ids"]]
    if change == "terminate":
        assert len(requests) == n
        decide(k, a, record, "stop", comment="停止本批")
        assert k.row("tasks", affected)["data"]["state"] == "cancelled"
    else:
        assert len(requests) == n + 2
        decide(k, a, record)
        assert k.atomic(lambda tx: goals.current_proof(tx, tx.get("tasks", affected)))
        if change == "revoke":
            k.command("disclosure.revoke", dict(disclosure_id=share), 1)
        else:
            accepted(k, first["project_id"], "v2", item)
        assert k.row("tasks", affected)["data"]["stale"]
        assert not retrieve(k, reader, people[0])["data"]["hits"]
    assert all(
        s == "succeeded" and k.atomic(lambda tx: goals.current_proof(tx, tx.get("tasks", t)))
        for t, s in baseline
    )
    assert all(private not in str(req) for req in requests)
