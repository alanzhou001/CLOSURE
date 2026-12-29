"""T42. Same mission and names, separate obligations and privileges."""

import pytest

from closure import verification
from closure.core import DomainError
from tests.support import task, world
from tests.test_domain_transactions import other_world
from tests.test_m4_identity import identity, bind


def lead(w, person, **p):
    return dict(project_id=w.project, lead_id=person, weight=2, hold=False, summary=False) | p


def test_t42_project_namespaces_handoff_and_identity_recusal(kernel):
    k = kernel
    k.settings.m4 = True
    a = world(k)
    b = other_world(k, a)
    same = identity(k)
    seats = [bind(k, same, w) for w in (a, b)]
    ids = []
    for w, role, sid in zip((a, b), ("研究作者", "工程复核"), seats, strict=True):
        k.command("participation.role", dict(participation_id=sid, role=role), 1)
        ids.append(w.graph([task("A", assigned_agent_id=w.agent)], mappings={"calculation": ["A"]})["A"])
        k.command("mandate.configure", lead(w, same))
    assert ids[0] != ids[1] and a.mission == b.mission
    for w, tid in zip((a, b), ids, strict=True):
        graph = k.row("graphs", w.project)["data"]
        assert graph["nodes"] == [tid] and graph["mappings"][0]["targets"][0]["task_id"] == tid
    assert len(k.row("missions", a.mission)["data"]["obligations"]) >= 2
    assert [k.row("participations", i)["data"]["role"] for i in seats] == ["研究作者", "工程复核"]
    a.schedule()
    [run] = k.rows("runs")
    assert not k.atomic(lambda tx: verification.independent(tx, run, b.agent))
    assert not k.atomic(lambda tx: verification.independent(tx, run, same))
    # A new global identity is an accountable lead only in the first project.
    w = type(a)(**vars(a))
    w.agent = k.command(
        "agent.create", dict(project_id=a.project, spec=a.spec | {"name": "接任"}, allocations=[])
    )["resource"]["id"]
    next_id = identity(k, "New")
    bind(k, next_id, w)
    assert k.atomic(lambda tx: verification.independent(tx, run, w.agent))
    graph = k.row("graphs", a.project)
    old = k.row("mandates", b.project)
    k.command("mandate.configure", lead(a, next_id), 1)
    with pytest.raises(DomainError, match="STALE_VERSION"):
        k.command("mandate.configure", lead(a, same), 1)
    with pytest.raises(DomainError) as forbidden:
        k.command("mandate.configure", lead(b, next_id), 1)
    assert forbidden.value.code == "SCOPE_DENIED"
    [log] = k.row("mandates", a.project)["data"]["history"]
    assert (log["previous_id"], log["next_id"]) == (same, next_id)
    assert ids[0] in [r["id"] for r in log["outstanding"]]
    assert ids[1] not in [r["id"] for r in log["outstanding"]]
    assert k.row("graphs", a.project) == graph
    k.command("participation.revoke", dict(participation_id=seats[0]), 2)
    assert k.row("runs", run["id"])["data"]["stop_requested"]
    assert k.row("mandates", b.project) == old
    assert k.row("participations", seats[1])["data"]["state"] == "active"
    assert k.row("mandates", a.project)["data"]["lead_id"] == next_id
    assert not k.atomic(lambda tx: verification.independent(tx, run, b.agent))
    assert b.schedule()


def test_t42_hold_never_grants_execution_or_closes_pending_work(kernel):
    k = kernel
    k.settings.m4 = True
    w = world(k)
    i = identity(k)
    sid = bind(k, i, w)
    w.graph([task("A")])
    grants = k.rows("grants")
    k.command("mandate.configure", lead(w, i, hold=True))
    assert not w.schedule() and not k.rows("runs")
    k.command("participation.revoke", dict(participation_id=sid), 1)
    d = k.row("mandates", w.project)["data"]
    assert d["lead_id"] is None and d["history"][0]["outstanding"]
    assert k.rows("grants") == grants and not w.schedule()
    with pytest.raises(DomainError) as forbidden:
        k.command("mandate.configure", lead(w, i), 2)
    assert forbidden.value.code == "SCOPE_DENIED"
