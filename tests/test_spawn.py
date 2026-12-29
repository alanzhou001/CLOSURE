"""T43. Authorization is a decision set. An actual tool choice creates a real descendant."""

import pytest

from closure import runner, execution
from closure.core import DomainError
from tests.test_teamwork import approve, decide, fixture, loopback, propose, read, work


@pytest.mark.parametrize("choice", ["spawn", "self"])
def test_t43_child_is_optional_and_shares_the_parent_ceiling(kernel, tmp_path, monkeypatch, choice):
    k = kernel
    k.settings.global_slots = k.settings.project_slots = 1

    async def pick(message):
        if "alternative" in message:
            if choice == "self":
                message["allowed"] = message["alternative"]
            else:
                assert message["allowed"]["tool"] == "team.spawn"

    a, calls, people = fixture(k, tmp_path, monkeypatch, intercept=pick)
    doc = work(k, spawn=True, pool=people[:1])
    doc["limit"] = 5
    q = propose(k, a, doc)
    assert q["review"]["work"]["calls"] == 9
    approve(k, a, q)
    [parent] = k.rows("agents")
    before = k.rows("applications")[0]["meta"]["holds"]
    with loopback(k):
        runner.tick(k)
        [link] = k.rows("delegations")
        d = link["data"]
        assert d["choice"] == choice and d["principal_id"] == parent["id"]
        assert k.rows("runs")[0]["data"]["state"] == "yielded"
        if choice == "spawn":
            child = k.row("agents", d["executor_id"])
            assert child["data"]["depth"] == 1
            assert child["data"]["parent_id"] == child["data"]["root_id"] == parent["id"]
            assert child["meta"]["seat_id"] == parent["meta"]["seat_id"]
            spec = k.row("agent_specs", child["data"]["current_spec_id"])["data"]["spec"]
            assert not spec["limits"]["can_spawn"] and len(spec["tool_ids"]) == 1
            grants = [r["data"] for r in k.rows("grants") if r["data"]["principal_id"] == child["id"]]
            assert len(grants) == 4 and all(g["scope"]["id"] == d["child_task_id"] for g in grants)
            assert not any("agent.create" in g["actions"] for g in grants)
        else:
            assert len(k.rows("agents")) == 1 and d["executor_id"] == parent["id"]
        assert (
            k.rows("applications")[0]["meta"]["holds"][d["child_task_id"]] == before[d["child_task_id"]]
        )
        runner.tick(k, True)
        runner.tick(k, True)
    result = read(k, a, q["intake_id"])["delivery"]
    assert result["state"] == "submitted" and result["calls"] == 5
    start, child, end = k.rows("runs")
    assert end["data"]["agent_id"] == parent["id"] and child["data"]["agent_id"] == d["executor_id"]
    assert start["data"]["execution_round_id"] == end["data"]["execution_round_id"]
    assert len(k.rows("delegations")) == 1 and len(calls) == 7
    decide(k, a, result)
    k.atomic(execution.sweep)
    assert all(r["data"]["state"] == "archived" for r in k.rows("agents"))
    assert not any(b["data"]["earmarked"] for b in k.rows("budgets"))


@pytest.mark.parametrize("fault", ["extra", "budget", "both", "missing", "reuse", "short"])
def test_t43_refuse_privilege_or_budget_expansion(kernel, tmp_path, monkeypatch, fault):
    k = kernel

    async def inject(req):
        allowed = req["allowed"]
        if allowed["tool"].startswith("team."):
            if fault == "extra":
                allowed["arguments"]["tool"] = "sandbox.patch"
            elif fault == "budget":
                allowed["arguments"]["limit_micro"] += 1
            else:
                allowed["tool"] = "team.spawn" if fault == "missing" else "team.delegate"

    a, calls, people = fixture(k, tmp_path, monkeypatch, intercept=inject)
    doc = work(k, spawn=fault != "missing", delegate=fault in ("both", "missing"), retries=0)
    if fault in ("short", "both"):
        if fault == "short":
            doc["orchestration"]["max_calls"] = 4
        with pytest.raises(DomainError):
            propose(k, a, doc)
        assert len(calls) == 2 and not k.rows("agents")
        return
    approve(k, a, propose(k, a, doc))
    with loopback(k):
        runner.tick(k, True)
    assert len(calls) == 3 and len(k.rows("runs")) == 1
    assert k.rows("runs")[0]["data"]["state"] == "failed"
    assert not k.rows("delegations") and not any(r["data"]["depth"] for r in k.rows("agents"))
