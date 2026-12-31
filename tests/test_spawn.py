"""T43. Authorization is a decision set. An actual tool choice creates a real descendant."""

from itertools import pairwise

import pytest

from closure import runner, execution
from closure.core import DomainError, parse
from tests.test_teamwork import approve, decide, fixture, loopback, propose, read, work


@pytest.mark.parametrize("choice", ["spawn", "self"])
@pytest.mark.parametrize("envelope", [True, False])
def test_t43_child_is_optional_and_shares_the_parent_ceiling(
    kernel, tmp_path, monkeypatch, choice, envelope
):
    k = kernel
    k.settings.global_slots = k.settings.project_slots = 1

    async def pick(message):
        if "alternative" in message:
            if choice == "self":
                message["allowed"] = message["alternative"]
            else:
                assert message["allowed"]["tool"] == "team.spawn"
            if envelope:
                message["allowed"] = {
                    ("allowed" if choice == "spawn" else "alternative"): message["allowed"]
                }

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


def test_t43_one_named_choice_cannot_add_arguments_or_alias_the_other_option():
    import json
    from closure.crew_tools import select_authorized

    one = dict(tool="team.spawn", arguments=dict(scope="0123456789abcdef", calls=2, depth=1))
    other = one | dict(tool="team.self")
    offered = dict(allowed=one, alternative=other)
    for key, value in offered.items():
        for form in (value, {key: value}):
            assert select_authorized(json.dumps(form), offered) is value
    for bad in [
        offered,
        dict(allowed=other),
        dict(alternative=one),
        dict(allowed={"allowed": one}),
        dict(allowed=one, extra=None),
        dict(allowed=one | dict(tool="unlisted")),
        dict(allowed=one | dict(arguments=one["arguments"] | dict(calls=3))),
        dict(allowed=one | dict(arguments=one["arguments"] | dict(depth=True))),
        dict(allowed=one | dict(arguments=one["arguments"] | dict(calls=2.0))),
    ]:
        with pytest.raises(DomainError, match="SCOPE_DENIED"):
            select_authorized(json.dumps(bad), offered)
    with pytest.raises(ValueError):
        select_authorized('{"allowed": {}, "allowed": {} }', offered)


@pytest.mark.parametrize(
    "shared,enabled,choices",
    [
        pytest.param(True, (True, True), ("spawn", "spawn"), id="shared"),
        pytest.param(False, (True, True), ("spawn", "spawn"), id="separate"),
        pytest.param(True, (True, True), ("spawn", "self"), id="choose-self"),
        pytest.param(True, (True, False), ("spawn",), id="only-first"),
        pytest.param(True, (False, True), ("spawn",), id="only-second"),
    ],
)
def test_t43_creation_is_scoped_to_each_approved_commission(
    kernel, tmp_path, monkeypatch, shared, enabled, choices
):
    """One directory identity can have a separate approval in each project."""
    k = kernel
    k.settings.global_slots = 2
    k.settings.project_slots = k.settings.verification_slots = 1
    selected = []

    async def choose(message):
        if "alternative" not in message:
            return
        assert message["allowed"]["tool"] == "team.spawn"
        assert message["alternative"]["tool"] == "team.self"
        if choices[len(selected)] == "self":
            message["allowed"] = message["alternative"]
        selected.append(message["allowed"]["tool"].split(".")[-1])

    owner, calls, people = fixture(k, tmp_path, monkeypatch, intercept=choose)
    approvals = []
    for i, may_create in enumerate(enabled):
        person = people[0 if shared else i]
        draft = work(k, pool=[person], spawn=may_create, retries=0)
        draft["project_name"] = f"scope-{i}"
        packet = propose(k, owner, draft)
        assert packet["review"]["work"]["calls"] == 4 + int(may_create)
        app_id = approve(k, owner, packet)["resource"]["id"]
        app = k.row("applications", app_id)
        assert {item["identity_id"] for item in app["meta"]["work"]["assignments"]} == {person}
        approvals.append((packet["intake_id"], app, person, may_create))

    assert len(k.rows("projects")) == len(k.rows("agents")) == len(calls) == 2
    assert not k.rows("delegations")
    with loopback(k):
        runner.tick(k, True)
        runner.tick(k, True)

    assert tuple(selected) == choices
    assert len(k.rows("delegations")) == sum(enabled)
    assert len(k.rows("agents")) == 2 + choices.count("spawn")
    assert len(k.rows("reviews")) == 4 and all(x["data"]["status"] == "pass" for x in k.rows("reviews"))
    intervals = {}
    actual = []
    for intake_id, app, person, may_create in approvals:
        pid = app["data"]["project_id"]
        tasks = app["data"]["task_ids"]
        delivery = read(k, owner, intake_id)["delivery"]
        assert delivery["state"] == "submitted" and delivery["held_calls"] == 0
        assert delivery["calls"] == 4 + int(may_create)
        participants = [r for r in k.rows("agents") if r["data"]["home_project_id"] == pid]
        [parent] = [r for r in participants if not r["data"]["parent_id"]]
        spec = k.row("agent_specs", parent["data"]["current_spec_id"])["data"]["spec"]
        assert spec["limits"]["can_spawn"] == may_create
        runs = [r for r in k.rows("runs") if r["data"]["task_id"] in tasks]
        assert len(runs) == 2 + int(may_create)
        for run in runs:
            intervals.setdefault(person, []).append(
                (parse(run["meta"]["started_at"]), parse(run["meta"]["ended_at"]))
            )
        links = [r["data"] for r in k.rows("delegations") if r["meta"]["project_id"] == pid]
        if not may_create:
            assert not links and participants == [parent]
            continue
        [link] = links
        actual.append(link["choice"])
        assert {link["parent_task_id"], link["child_task_id"]} == set(tasks)
        assert link["principal_id"] == parent["id"]
        before, after = [r for r in runs if r["data"]["task_id"] == link["parent_task_id"]]
        assert before["data"]["execution_round_id"] == after["data"]["execution_round_id"]
        if link["choice"] == "self":
            assert link["executor_id"] == parent["id"] and participants == [parent]
        else:
            [child] = [r for r in participants if r["data"]["parent_id"] == parent["id"]]
            assert child["id"] == link["executor_id"]
            assert child["meta"]["seat_id"] == parent["meta"]["seat_id"]
            grants = [g["data"] for g in k.rows("grants") if g["data"]["principal_id"] == child["id"]]
            assert grants and all(
                g["scope"] == {"kind": "task", "id": link["child_task_id"]} for g in grants
            )
    assert sorted(actual) == sorted(choices)
    assert len(intervals) == (1 if shared else 2)
    for spans in intervals.values():
        assert all(end <= start for (_, end), (start, _) in pairwise(sorted(spans)))

    for index, (intake_id, app, _, _) in enumerate(reversed(approvals)):
        decide(k, owner, read(k, owner, intake_id)["delivery"])
        assert k.row("applications", app["id"])["data"]["delivery_state"] == "accepted"
        if index == 0:
            assert read(k, owner, approvals[0][0])["delivery"]["state"] == "submitted"
    runner.tick(k)
    assert len(calls) == 10 + sum(enabled) and len(k.rows("runs")) == 4 + sum(enabled)
    assert all(a["data"]["state"] == "archived" for a in k.rows("agents"))
    assert not any(b["data"]["earmarked"] or b["data"]["reserved"] for b in k.rows("budgets"))
