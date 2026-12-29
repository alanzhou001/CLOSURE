"""Optional, non-transitive creation from an existing task and a sealed allowance."""

from copy import deepcopy

from . import budget, organization, teamwork
from .core import digest, parse, require


def available(tx, task):
    agents = tx.all("agents")
    return (
        sum(a["data"]["state"] != "archived" for a in agents) < 12
        and sum(a["data"]["home_project_id"] == tx.project(task) for a in agents) < 10
    )


def options(tx, app, task, instruction):
    if not app["meta"]["policy"].get("spawn"):
        return [instruction]
    # The model can choose isolation or run the exact same step itself. It
    # cannot name a new actor, write its prompt, select a model or set quotas.
    result = [instruction | dict(tool="team.self")]
    if available(tx, task):
        result.insert(0, instruction | dict(tool="team.spawn"))
    return result


def create(tx, task, app, parent_id):
    """Issue only task-scoped capabilities. Resources, routes and evidence stay pinned."""
    parent = tx.get("agents", parent_id)
    a = task["meta"]["assignment"]
    require(
        a["agent_id"] == parent_id
        and not parent["data"]["depth"]
        and app["meta"]["policy"].get("spawn")
        and available(tx, task)
        and not any(r["data"]["parent_id"] == parent_id for r in tx.all("agents")),
        "SPAWN_LIMIT",
    )
    until = app["meta"]["policy"]["until"]
    remaining = int((parse(until) - tx.now).total_seconds())
    require(remaining > 0, "APPROVAL_STALE")
    spec = deepcopy(tx.get("agent_specs", a["spec_id"])["data"]["spec"])
    spec.update(
        name=spec["name"][:80] + " · 临时计算",
        objective=task["data"]["objective"],
        instructions="仅在指定任务中调用已批准的工具。返回候选证据，等待独立核验。",
        ttl_seconds=remaining,
        tool_ids=[a["tool"]],
        model_id=a["model"],
        fallback_model_ids=[],
    )
    spec["limits"].update(max_children=0, max_depth=0, max_nodes=1, can_spawn=False)
    # Local execution slots are charged on the existing ancestor path. The
    # gateway's calls/money remain the SAME entries in holds[task_id].
    shares = [dict(unit="calls", amount=1 + app["meta"]["policy"]["retries"])]
    tx.composing = app["data"]["proposal_id"]
    try:
        child = organization.agent(
            tx,
            dict(project_id=tx.project(task), spec=spec, allocations=shares),
            None,
            managed_parent=parent,
        )
    finally:
        tx.composing = None
    child["meta"].update(
        assigned_only=True,
        commission=app["data"]["proposal_id"],
        seat_id=a["seat_id"],
        created_for=task["id"],
    )
    budget.delegate(tx, parent, child, task, shares)
    team = tx.get("teams", a["team_id"])
    organization.command(
        tx,
        "team.member",
        dict(team_id=team["id"], agent_id=child["id"], role="受限计算", action="add"),
        team["version"],
    )
    for cap, actions in teamwork.permissions(a):
        organization.grant(
            tx,
            dict(
                grant_id=None,
                action="grant",
                scope=dict(kind="task", id=task["id"]),
                actions=actions,
                capability_id=cap,
                principal_id=child["id"],
                expires_at=child["data"]["expires_at"],
            ),
            None,
        )
    # The only approved mutation is to the assignee. Preserve the prior hash
    # in the record, and verify the new binding before committing the handoff.
    tx.touch(task)["data"]["assigned_agent_id"] = child["id"]
    a.update(agent_id=child["id"], spec_id=child["data"]["current_spec_id"])
    m = task["meta"]
    m.update(original_approval=m["approved_task"], approved_task=digest(teamwork.locked(task)))
    teamwork.scope(tx, task)
    return child
