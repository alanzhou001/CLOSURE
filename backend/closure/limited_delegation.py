"""One approved step. Use a teammate or let an authorized parent choose isolation."""

from . import execution, goals, spawning, teamwork
from .core import digest, require, stamp


def validate(draft):
    opts = draft["orchestration"]
    if not (opts.get("delegate") or opts.get("spawn")):
        return
    tasks = draft["tasks"]
    require(
        opts["mode"] == "auto"
        and not (opts.get("delegate") and opts.get("spawn"))
        and "target" not in draft
        and len(tasks) == 2
        and tasks[1]["method"] == "synthesis"
        and tasks[0]["method"] in ("extract", "compare", "study")
        and not tasks[0]["depends_on"]
        and tasks[1]["depends_on"] == [tasks[0]["key"]],
        "SCOPE_DENIED",
        "一次有界委派只接受一项取数或计算任务和一项依赖它的说明。",
    )


def prepare(tx, app):
    m = app["meta"]
    if not (m["policy"].get("delegate") or m["policy"].get("spawn")):
        return
    first, second = m["work"]["assignments"]
    require(
        (first["identity_id"] == second["identity_id"]) == bool(m["policy"].get("spawn"))
        and second["route"] == "primary", "SCOPE_DENIED"
    )
    child = tx.get("tasks", m["mapping"][first["key"]])
    parent = tx.get("tasks", m["mapping"][second["key"]])
    tx.private(child)["meta"]["wait_for_delegation"] = parent["id"]
    tx.private(parent)["meta"]["release_child"] = child["id"]
    goals.refresh(tx, app["data"]["project_id"])


def request(tx, run):
    task = tx.get("tasks", run["data"]["task_id"])
    if not (child_id := task["meta"].get("release_child")):
        return None
    app = teamwork.scope(tx, task)
    child = tx.get("tasks", child_id)
    a = child["meta"]["assignment"]["plan"]
    require(
        child["meta"]["wait_for_delegation"] == task["id"]
        and child["meta"]["work_id"] == app["id"]
        and child["id"] in task["meta"]["handoff_ids"]
        and run["data"]["segment_kind"] == "work"
        and (app["meta"]["policy"].get("delegate") or app["meta"]["policy"].get("spawn"))
        and not task["meta"].get("delegation_id"),
        "SCOPE_DENIED",
    )
    directive = dict(
        tool="team.delegate",
        arguments=dict(
            child=a["key"],
            method=a["method"],
            depth=1,
            calls=a["calls"],
            limit_micro=a["micro"],
            scope=digest([a, app["data"]["digest"]])[:16],
        ),
    )
    return spawning.options(tx, app, child, directive)


def release(tx, run, returned):
    execution.validate(tx, run)
    allowed = request(tx, run) or []
    required = next((opt for opt in allowed if digest(returned)==digest(opt)), None)
    require(required, "SCOPE_DENIED")
    parent = tx.get("tasks", run["data"]["task_id"])
    child = tx.get("tasks", parent["meta"]["release_child"])
    app = teamwork.scope(tx, child)
    require(
        app["meta"]["holds"][child["id"]]["calls"] == required["arguments"]["calls"]
        and not child["data"]["execution_rounds"]
        and child["data"]["state"] == "ready"
        and not any(e["data"]["parent_task_id"] == parent["id"] for e in tx.all("delegations")),
        "INVALID_TRANSITION",
    )
    key = required["tool"]
    principal = run["meta"]["principal_agent_id"]
    if key == "team.spawn":
        spawning.create(tx, child, app, principal)
    executor = child["meta"]["assignment"]["agent_id"]
    # Continue the exact same immutable task and round using one existing
    # recovery point. The parent holds no slot or lease while waiting.
    execution.yield_run(tx, run, "delegate")
    goals._state(tx, parent, "blocked", "AWAIT_CHILD")
    point = execution.point(tx, run, parent, "delegate")
    record = tx.add(
        "delegations",
        dict(
            parent_task_id=parent["id"],
            parent_run_id=run["id"],
            child_task_id=child["id"],
            resume_task_id=parent["id"],
            state="waiting",
            choice={"team.delegate":"reuse", "team.spawn":"spawn", "team.self":"self"}[key],
            principal_id=principal, executor_id=executor,
            expires_at=tx.get("agents",executor)["data"]["expires_at"],
        ),
        dict(
            project_id=tx.project(parent),
            graph_revision=run["meta"]["graph_revision"],
            point_id=point,
            grant_digest=digest(required),
            depth=1,
            limits=required["arguments"],
        ),
    )
    parent["meta"].pop("release_child")
    parent["meta"]["delegation_id"] = record["id"]
    tx.private(child)["meta"].pop("wait_for_delegation")
    child["meta"].update(parent_segment=run["id"], ready_since=stamp(tx.now))
    tx.private(run)["meta"].update(tool_digest=digest(required), delegate_id=record["id"])
    tx.touch(app)
    return record["id"]
