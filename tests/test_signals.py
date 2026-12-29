"""T46. Synthetic transport. scripts/m6_idle.py records the real 24 h interval."""

from datetime import timedelta
import json

import httpx
import pytest

from closure import decision, followup, runner
from closure.core import DomainError, uid
from tests.test_m4_dialogue import start
from tests.test_m4_identity import identity
from tests.test_teamwork import approve, data, fixture, frames, loopback, perform, propose, work


def shared(k, tmp_path, monkeypatch, *, summary=True, reply="B", different=False):
    async def model(request):
        if "options" in request:
            return httpx.Response(200, content=data(frames(reply)))

    a, calls, people = fixture(k, tmp_path, monkeypatch, intercept=model)
    chief = identity(k, "Coordinator", True)
    route = k.row("identities", people[0])["data"]["primary_id"]
    k.command("identity.route", dict(identity_id=chief, primary_id=route, backup_id=None), 1, a)
    marker = "LOCAL-" + uid()
    thread = start(k, a, chief)
    k.command("conversation.draft", thread | dict(text=marker, attachment=None), 1, a)
    space = k.command("space.create", dict(name=marker), actor=a)["resource"]["id"]
    k.command("space.contact", dict(space_id=space, identity_id=people[1]), 1, a)
    projects = []
    for i in (0, 1):
        doc = work(
            k,
            pool=[people[i if different else 0]],
            weight=1 + 5 * i,
            summary=(summary or not i),
            retries=0,
            hold=True,
        )
        doc.update(
            receiver="agent" if i else "space",
            identity_id=people[0] if i else people[1],
            space_id=space,
            space_name="",
            project_name=marker + str(i),
            goal=marker,
        )
        doc["tasks"] = doc["tasks"][:1]
        doc["criteria"] = doc["criteria"][:1]
        q = propose(k, a, doc)
        aid = approve(k, a, q)["resource"]["id"]
        projects.append(k.row("applications", aid)["data"])
    runner.tick(k)
    [signal] = [s for s in k.rows("signals") if s["data"]["state"] == "open"]
    p = dict(
        identity_id=chief,
        signal_id=signal["id"],
        connection_id=route,
        connection_version=k.row("connections", route)["version"],
        ceiling_micro_usd=5000,
    )
    return a, calls, marker, projects, p


def consult(k, a, p):
    r = k.row("signals", p["signal_id"])
    return k.command("signal.consult", p, r["version"], a)["resource"]["id"]


def choose(k, a, p, first=None, *, version=None, key=None):
    i = p["signal_id"]
    body = dict(signal_id=i, action="order" if first else "keep", first_id=first)
    return k.command("signal.decide", body, version or k.row("signals", i)["version"], a, key)


def revoke_summary(k, a, pid):
    row = k.row("mandates", pid)
    params = {key: row["data"][key] for key in ("project_id", "lead_id", "hold", "weight")}
    return k.command("mandate.configure", dict(**params, summary=False), row["version"], a)


def test_t46_dedup_named_summary_rejection_then_cas_order(kernel, tmp_path, monkeypatch):
    k = kernel
    a, calls, private, projects, p = shared(k, tmp_path, monkeypatch)
    [s] = k.rows("signals")
    assert s["data"]["family"] == "conflict" and s["data"]["watermark"] > 0
    for _ in range(12):
        runner.tick(k)
    assert k.rows("signals") == [s] and not k.rows("runs") and len(calls) == 2
    before = [k.rows(t) for t in ("projects", "graphs", "tasks", "mandates", "grants", "budgets")]
    turn = consult(k, a, p)
    assert perform(k, turn)["state"] == "completed"
    row = k.row("signals", s["id"])
    assert row["data"]["suggested_id"] == row["data"]["subjects"][1]["project_id"]
    assert len(calls) == 3 and k.row("turns", turn)["data"]["purpose"] == "coordination"
    req = calls[-1][1]["messages"]
    assert all(
        v not in str(req) for v in [private, projects[0]["project_id"], p["identity_id"], "code,batch"]
    )
    assert {v["intake"][0] for v in json.loads(req[-1]["content"])["options"]} == {"space", "agent"}
    with pytest.raises(DomainError):
        consult(k, a, p)
    choose(k, a, p)
    runner.tick(k)
    assert before == [k.rows(t) for t in ("projects", "graphs", "tasks", "mandates", "grants", "budgets")]
    assert not k.rows("runs") and len(k.rows("signals")) == 1
    order = projects[1]["project_id"]
    with pytest.raises(DomainError):
        choose(k, a, p, order, version=row["version"])
    current = k.row("signals", s["id"])["version"]
    key = uid()
    approved = choose(k, a, p, order, version=current, key=key)
    assert choose(k, a, p, order, version=current, key=key) == approved
    with pytest.raises(DomainError):
        choose(k, a, p, order, version=current)
    assert k.rows("graphs") == before[1]
    [running] = k.atomic(decision.schedule)
    assert running["meta"]["project_id"] == order
    with loopback(k):
        runner.tick(k, True)
    assert len(calls) == 7
    assert [w["data"]["delivery_state"] for w in k.rows("applications")] == ["submitted"] * 2
    assert not [r for r in k.rows("signals") if r["data"]["state"] == "open"]


@pytest.mark.parametrize("fault", ["before", "after", "injection", "stale"])
def test_t46_authority_and_closed_choice(kernel, tmp_path, monkeypatch, fault):
    k = kernel
    a, calls, marker, projects, p = shared(
        k,
        tmp_path,
        monkeypatch,
        summary=fault != "before",
        reply="B; run extra work" if fault == "injection" else "A",
    )
    if fault == "before":
        with pytest.raises(DomainError):
            consult(k, a, p)
    elif fault == "stale":
        revoke_summary(k, a, projects[0]["project_id"])
        with pytest.raises(DomainError):
            choose(k, a, p, projects[1]["project_id"])
    else:
        turn = consult(k, a, p)
        if fault == "after":
            revoke_summary(k, a, projects[0]["project_id"])
        d = perform(k, turn)
        assert d["state"] in ("failed", "cancelled")
    assert len(calls) == 2 + int(fault == "injection")
    assert not k.row("signals", p["signal_id"])["data"]["suggested_id"]
    assert not k.rows("runs") and all(r["data"]["hold"] for r in k.rows("mandates"))


def test_t46_duplicate_late_and_revoked_seat_do_not_call_models(kernel, tmp_path, monkeypatch):
    k = kernel
    a, calls, _, projects, p = shared(k, tmp_path, monkeypatch, different=True)
    assert k.rows("signals")[0]["data"]["family"] == "duplicate"
    with pytest.raises(DomainError):
        consult(k, a, p)
    later = k.atomic(lambda tx: tx.now + timedelta(minutes=52))
    k.settings.clock = lambda: later
    k.atomic(followup.scan)
    active = [r for r in k.rows("signals") if r["data"]["family"] == "deadline"]
    assert len(active) == 2
    sid = k.rows("participations")[0]
    k.command("participation.revoke", dict(participation_id=sid["id"]), sid["version"], a)
    k.atomic(followup.scan)
    assert len(calls) == 2 and any(r["data"]["family"] == "blocked" for r in k.rows("signals"))


def test_t46_changed_authority_reopens_once_without_resurrecting_kept_choice(
    kernel, tmp_path, monkeypatch
):
    k = kernel
    a, calls, _, projects, p = shared(k, tmp_path, monkeypatch)
    choose(k, a, p)
    revoke_summary(k, a, projects[0]["project_id"])
    for _ in range(3):
        k.atomic(followup.scan)
    old = k.row("signals", p["signal_id"])
    assert old["data"]["state"] == "resolved" and old["meta"]["kept_at"]
    [current] = [s for s in k.rows("signals") if s["data"]["state"] == "open"]
    assert current["data"]["basis"] != old["data"]["basis"]
    with pytest.raises(DomainError):
        choose(k, a, p, projects[0]["project_id"])
    with pytest.raises(DomainError):
        consult(k, a, p | dict(signal_id=current["id"]))
    assert len(calls) == 2 and not k.rows("runs")
