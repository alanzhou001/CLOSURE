"""T04/T05 and T08. All identities, grants and allocations originate in real commands."""

from datetime import timedelta

import pytest
from closure import budget, execution
from closure.core import DomainError, parse

from tests.support import task, world
from tests.test_runtime_transactions import calls, race


def _state(k, kind, ident, state):
    row = k.row(kind + "s", ident)
    return k.command(
        "entity.state", {"resource": {"kind": kind, "id": ident}, "state": state}, row["version"]
    )


def _spawn(k, w, actor, name, amount=1, **changes):
    return k.command(
        "agent.create",
        {
            "project_id": w.project,
            "spec": w.spec | {"name": name} | changes,
            "allocations": [{"unit": "calls", "amount": amount}],
        },
        actor=actor,
    )["resource"]["id"]


def _work(k, w, agent_id, key):
    w.graph([task(key, assigned_agent_id=agent_id, max_attempts=1)])
    [run] = w.schedule()
    lease, actor = w.claim()
    assert lease["run_id"] == run["id"] and lease["agent_id"] == agent_id
    return lease, actor


def _settle_and_stop(k, lease, actor, amount=1):
    ident = lease["run_id"]
    charge = k.atomic(lambda tx: budget.begin(tx, ident, "call"))
    k.atomic(lambda tx: budget.settle(tx, charge, amount))
    result = {
        "status": "failed",
        "output_refs": [],
        "usage": [{"unit": "calls", "amount": amount}],
        "error_code": "INVALID_INPUT",
    }
    k.atomic(
        lambda tx: execution.finish(
            tx, tx.get("runs", ident), {"run_id": ident, "fence": lease["fence"], "result": result}
        ),
        actor,
    )
    assert k.row("runs", ident)["data"]["state"] == "failed"


def test_t04_shared_teams_stewardship_and_old_spec_retention(kernel):
    w = world(kernel)
    project = kernel.command("project.create", {"mission_id": w.mission, "name": "second"})["resource"][
        "id"
    ]
    assert project != w.project
    assert kernel.row("missions", w.mission)["data"]["first_project_id"] == w.project
    lease, actor = _work(kernel, w, w.agent, "original")
    specs_before = lease["binding"]["spec"]
    grant_ids = {g["id"] for g in kernel.rows("grants")}

    def make_team(name):
        ident = kernel.command("team.create", {"project_id": w.project, "name": name}, actor=actor)[
            "resource"
        ]["id"]
        kernel.command(
            "team.member",
            {"team_id": ident, "agent_id": w.agent, "role": "analyst", "action": "add"},
            1,
            actor=actor,
        )
        kernel.command("scope.steward", {"kind": "team", "scope_id": ident, "agent_id": w.agent}, 2)
        return ident

    left, right = make_team("left"), make_team("right")
    _state(kernel, "team", left, "archived")
    assert kernel.row("teams", left)["data"]["members"][0]["left_at"]
    assert kernel.row("teams", right)["data"]["members"][0]["left_at"] is None
    assert kernel.row("teams", right)["data"]["steward_id"] == w.agent
    _state(kernel, "team", left, "active")
    assert kernel.row("teams", left)["data"]["steward_id"] is None
    assert kernel.row("teams", left)["data"]["members"][0]["left_at"]
    assert {g["id"] for g in kernel.rows("grants")} == grant_ids
    with pytest.raises(DomainError):
        _state(kernel, "agent", w.agent, "archived")
    with pytest.raises(DomainError):
        _state(kernel, "project", w.project, "archived")
    _settle_and_stop(kernel, lease, actor)
    version = kernel.row("agents", w.agent)["version"]
    kernel.command(
        "agent.revise", {"agent_id": w.agent, "spec": w.spec | {"role": "second version"}}, version
    )
    assert kernel.row("agent_specs", lease["spec_id"])["data"]["spec"] == specs_before
    assert kernel.row("runs", lease["run_id"])["meta"]["binding"]["spec"] == specs_before
    w.graph([task("again", assigned_agent_id=w.agent)])
    [queued] = w.schedule()
    assert queued["meta"]["binding"]["agent_spec_revision"] == 2
    _state(kernel, "agent", w.agent, "paused")
    assert (
        kernel.atomic(lambda tx: execution.claim(tx, {"runtime_ids": [w.runtime]}), w.w)["lease"] is None
    )
    assert kernel.row("runs", queued["id"])["data"]["state"] == "cancelled"
    assert calls(kernel)["reserved"] == 0


def test_t05_hierarchy_grant_intersection_and_last_child_race(kernel):
    w = world(kernel, limit=10)
    lease, actor = _work(kernel, w, w.agent, "root")
    with pytest.raises(DomainError):
        _spawn(kernel, w, actor, "excess", 10)
    with pytest.raises(DomainError):
        kernel.command(
            "agent.create",
            {"project_id": w.project, "spec": w.spec, "allocations": [], "parent_id": w.agent},
            actor=actor,
        )
    tool = kernel.command(
        "capability.configure",
        {
            "capability_id": None,
            "kind": "tool",
            "alias": "not_in_parent",
            "mode": "simulated",
            "config_ref": "simulator.copy",
            "enabled": True,
        },
    )["resource"]["id"]
    with pytest.raises(DomainError):
        _spawn(kernel, w, actor, "excess-tools", tool_ids=[tool])
    child = _spawn(kernel, w, actor, "first", 4)

    def attempt():
        try:
            return _spawn(kernel, w, actor, "competing")
        except DomainError as exc:
            assert exc.code == "SPAWN_LIMIT"
            return None

    results = race(attempt, attempt)
    assert results.count(None) == 1
    assert len(kernel.rows("agents")) == 3
    _settle_and_stop(kernel, lease, actor)
    with pytest.raises(DomainError):
        _state(kernel, "agent", w.agent, "archived")
    lease, actor = _work(kernel, w, child, "child")
    grandchild = _spawn(kernel, w, actor, "grandchild", 2)
    assert kernel.row("agents", grandchild)["data"]["depth"] == 2
    assert kernel.row("agents", grandchild)["data"]["root_id"] == w.agent
    assert calls(kernel)["earmarked"] == 4
    _settle_and_stop(kernel, lease, actor)
    lease, actor = _work(kernel, w, grandchild, "grandchild")
    with pytest.raises(DomainError) as exc:
        _spawn(kernel, w, actor, "too-deep")
    assert exc.value.code == "SPAWN_LIMIT"
    [grant] = [
        g
        for g in kernel.rows("grants")
        if g["data"]["principal_id"] == w.agent and g["data"]["capability_id"] == w.runtime
    ]
    kernel.command(
        "grant.configure",
        {"action": "revoke", "grant_id": grant["id"], "reason": "root grant expired"},
        grant["version"],
    )
    with pytest.raises(DomainError):
        kernel.atomic(lambda tx: budget.begin(tx, lease["run_id"], "after_revoke"))
    kernel.atomic(execution.sweep)
    assert kernel.row("runs", lease["run_id"])["data"]["state"] == "cancelled"
    assert calls(kernel)["reserved"] == 0


def test_t05_project_lifetime_and_global_active_limits(kernel):
    w = world(kernel)

    def another(project, name):
        return kernel.command(
            "agent.create",
            {
                "project_id": project,
                "spec": w.spec | {"name": name, "context_scope_ids": [project]},
                "allocations": [],
            },
        )["resource"]["id"]

    others = [another(w.project, f"analyst-{n}") for n in range(9)]
    _state(kernel, "agent", others[-1], "archived")
    with pytest.raises(DomainError) as exc:
        another(w.project, "eleventh")
    assert exc.value.code == "SPAWN_LIMIT"
    project = kernel.command("project.create", {"mission_id": w.mission, "name": "more"})["resource"][
        "id"
    ]
    extra = [another(project, f"new-{n}") for n in range(3)]
    _state(kernel, "agent", extra[0], "paused")
    with pytest.raises(DomainError) as exc:
        another(project, "thirteenth")
    assert exc.value.code == "SPAWN_LIMIT"
    _state(kernel, "agent", extra[0], "archived")
    another(project, "now allowed")
    assert sum(a["data"]["state"] != "archived" for a in kernel.rows("agents")) == 12


def test_t05_ttl_drains_once_and_retains_unknown_meter(kernel):
    clock = kernel.settings.clock()
    kernel.settings.clock = lambda: clock
    w = world(kernel, limit=10)
    lease, actor = _work(kernel, w, w.agent, "root")
    child = _spawn(kernel, w, actor, "short", 4, kind="ephemeral", ttl_seconds=20)
    _settle_and_stop(kernel, lease, actor)
    lease, actor = _work(kernel, w, child, "child")
    assert parse(lease["lease_until"]) == clock + timedelta(seconds=20)
    with pytest.raises(DomainError):
        _spawn(kernel, w, actor, "longer", kind="ephemeral", ttl_seconds=25)
    charge = kernel.atomic(lambda tx: budget.begin(tx, lease["run_id"], "pending"))
    kernel.settings.clock = lambda: clock + timedelta(seconds=20)
    with pytest.raises(DomainError):
        kernel.atomic(lambda tx: execution.lease(tx, tx.get("runs", lease["run_id"])), actor)
    kernel.atomic(execution.sweep)
    assert kernel.atomic(execution.sweep) == 0
    assert kernel.row("agents", child)["data"]["state"] == "archived"
    assert kernel.row("runs", lease["run_id"])["data"]["state"] == "unknown"
    assert calls(kernel)["earmarked"] == 0
    assert calls(kernel)["unsettled"] == calls(kernel)["reserved"] == 1
    kernel.atomic(lambda tx: budget.settle(tx, charge, 1))
    assert calls(kernel)["settled"] == 2 and calls(kernel)["earmarked"] == calls(kernel)["reserved"] == 0
    assert kernel.row("agent_specs", lease["spec_id"])["data"]["spec"]["kind"] == "ephemeral"


def test_t08_parent_six_child_four_reserve_spend_three_release_one(kernel):
    w = world(kernel, limit=10)
    w.spec["limits"]["max_concurrency"] = 4
    kernel.command(
        "agent.revise", {"agent_id": w.agent, "spec": w.spec}, kernel.row("agents", w.agent)["version"]
    )
    lease, actor = _work(kernel, w, w.agent, "initial")
    child = _spawn(kernel, w, actor, "child", 4)
    _settle_and_stop(kernel, lease, actor)
    for n in range(5):
        _settle_and_stop(kernel, *_work(kernel, w, w.agent, f"parent{n}"))
    assert calls(kernel)["settled"] == 6 and calls(kernel)["earmarked"] == 4
    assert budget.available(calls(kernel)) == 0
    kernel.settings.project_slots = 4
    w.graph([task(f"child{n}", assigned_agent_id=child, max_attempts=1) for n in range(4)])
    assert len(w.schedule()) == 4
    assert calls(kernel)["reserved"] == 4 and calls(kernel)["earmarked"] == 0
    for amount in [1, 1, 1, 0]:
        _settle_and_stop(kernel, *w.claim(), amount)
    assert calls(kernel)["settled"] == 9 and calls(kernel)["earmarked"] == 1
    assert budget.available(calls(kernel)) == 0
    [account] = [a for a in kernel.rows("budgets") if a["data"]["scope"]["id"] == child]
    assert account["data"]["settled"] == 3 and budget.available(account["data"]) == 1
    _state(kernel, "agent", child, "archived")
    assert budget.available(calls(kernel)) == 1
    _settle_and_stop(kernel, *_work(kernel, w, w.agent, "final"))
    assert calls(kernel)["settled"] == 10 and calls(kernel)["earmarked"] == 0
