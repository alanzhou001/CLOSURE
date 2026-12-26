"""Deterministic planning. The controller never schedules a Run on a proposal alone."""

from copy import deepcopy

from .core import Tx, digest, ref, require, stamp


def input_hash(direct: list[str], predecessors: list[str]) -> str:
    """Data identity survives version renames. The exact version remains in the manifest."""
    return digest({"materials": sorted(set(direct)), "dependencies": sorted(predecessors)})


def snapshot(tx: Tx, project_id: str, limits: dict, iteration: int = 0) -> dict:
    project = tx.get("projects", project_id)
    data = project["data"]
    mission = tx.get("missions", data["mission_id"])["data"]
    graph = tx.get("graphs", project_id)["data"]
    tasks = [tx.get("tasks", ident) for ident in graph["nodes"]]
    return deepcopy(
        {
            "project_id": project_id,
            "version": project["version"],
            "graph_revision": data["graph_revision"],
            "criteria_version": mission["criteria_version"],
            "goal": mission["objective"],
            "acceptance": mission["acceptance"],
            "graph": graph,
            "knowledge_epoch": data["knowledge_epoch"],
            "policy_version": tx.system["meta"].get("policy_version", 1),
            "task_refs": [ref(t) for t in tasks],
            "progress_refs": [
                ref(t) for t in tasks if t["data"]["state"] == "succeeded" and not t["data"]["stale"]
            ],
            "blocked_refs": [ref(t) for t in tasks if t["data"]["state"] == "blocked"],
            "iteration": iteration,
            "no_progress_count": data["no_progress_count"],
            "coverage": "complete",
            "limits": limits,
        }
    )


def propose(plan: dict, graph: dict | None = None) -> dict:
    """Pure policy. A caller-supplied edit is still subject to the transactional DAG checks."""
    current = plan["graph"]
    if plan["coverage"] != "complete":
        kind, reason = "clarify", "需要完整计划及验收映射"
    elif plan["iteration"] >= plan["limits"]["max_iterations"] or plan["no_progress_count"] >= 3:
        kind, reason = "stop", "已达规划上限"
    elif graph is not None and (
        graph["project_id"],
        graph["base_revision"],
        graph["criteria_version"],
    ) == (plan["project_id"], plan["graph_revision"], plan["criteria_version"]):
        kind, reason = "revise", graph["reason"]
    elif graph is not None or current["criteria_version"] != plan["criteria_version"]:
        kind, reason = "clarify", "标准或图已变更，需要重新预览"
    elif {m["criterion_key"] for m in current["mappings"]} != {c["key"] for c in plan["acceptance"]}:
        kind, reason = "clarify", "验收映射不完整"
    elif len(plan["progress_refs"]) == len(plan["task_refs"]):
        kind, reason = "stop", "当前图已全部验收"
    else:
        kind, reason = "wait", "等待解除阻塞" if plan["blocked_refs"] else "等待执行或验收"
    return {
        "kind": kind,
        "reason": reason,
        "graph": graph if kind == "revise" else None,
        "progress_refs": plan["progress_refs"],
    }


def _facts(tx, task):
    project = tx.get("projects", task["data"]["project_id"])
    mission = tx.get("missions", project["data"]["mission_id"])
    return {
        "criteria_version": mission["data"]["criteria_version"],
        "accepted": mission["data"]["accepted_keys"],
        "blocker": task["data"]["blocked_reason"],
        "proof": task["meta"].get("review_id"),
    }


def begin(tx: Tx, task: dict, trigger: str, graph: dict | None = None):
    require(tx.actor["role"] == "K", "SCOPE_DENIED")
    require(bool(trigger and trigger.strip()))
    meta = task["meta"]
    project = tx.get("projects", task["data"]["project_id"])
    prior = [r for r in tx.all("_planning_rounds") if r["data"]["lineage_id"] == meta["lineage_id"]]
    for row in prior:
        if row["data"]["trigger"] == trigger:
            return row
    require(not tx.system["data"]["paused"], "PAUSED")
    require(not any(not r["data"]["closed"] for r in prior), "INVALID_TRANSITION")
    require(tx.scope_active(project["id"]), "SCOPE_DENIED")
    require(task["id"] in tx.get("graphs", project["id"])["data"]["nodes"], "SNAPSHOT_STALE")
    spec = next((a for a in tx.all("agents") if a["id"] == task["data"]["assigned_agent_id"]), None)
    if spec is None:
        spec = next((a for a in tx.all("agents") if a["data"]["home_project_id"] == project["id"]), None)
    require(spec is not None, "INVALID_TRANSITION")
    limits = tx.get("agent_specs", spec["data"]["current_spec_id"])["data"]["spec"]["limits"]
    maximum = min(3, limits["max_iterations"], *(r["data"]["maximum"] for r in prior))
    require(len(prior) < maximum, "NO_PROGRESS")
    require(task["data"]["state"] in ("ready", "pending", "blocked"), "INVALID_TRANSITION")
    state = snapshot(tx, project["id"], limits, len(prior))
    streak = max((r["data"] for r in prior), key=lambda r: r["round_no"], default={"streak": 0})["streak"]
    state["no_progress_count"] = streak
    tx.touch(task)["data"]["iteration"] = len(prior) + 1
    return tx.add(
        "_planning_rounds",
        {
            "lineage_id": meta["lineage_id"],
            "round_no": len(prior) + 1,
            "maximum": maximum,
            "trigger": trigger,
            "started_at": stamp(tx.now),
            "before": _facts(tx, task),
            "snapshot": state,
            "proposal": propose(state, graph),
            "closed": False,
            "task_id": task["id"],
            "project_id": project["id"],
            "streak": streak,
        },
    )


def settle(tx: Tx, row: dict):
    require(tx.actor["role"] == "K", "SCOPE_DENIED")
    data = row["data"]
    if data["closed"]:
        return row
    task = tx.get("tasks", data["task_id"])
    project = tx.get("projects", data["project_id"])
    before, after = data["before"], _facts(tx, task)
    gained = before["criteria_version"] == after["criteria_version"] and bool(
        set(after["accepted"]) - set(before["accepted"])
    )
    resolved = (
        before["blocker"]
        and not after["blocker"]
        and after["proof"]
        and before["proof"] != after["proof"]
        and not task["data"]["stale"]
    )
    streak = 0 if gained or resolved else data["streak"] + 1
    reason = (
        "NO_PROGRESS"
        if streak >= 3
        else "PLANNING_LIMIT"
        if data["round_no"] >= data["maximum"]
        else None
    )
    reasons = [
        name
        for name, met in (
            ("NO_PROGRESS", streak >= 3),
            ("PLANNING_LIMIT", data["round_no"] >= data["maximum"]),
        )
        if met
    ]
    tx.touch(row)["data"].update(
        closed=True,
        after=after,
        streak=streak,
        stop_reason=reason,
        stop_reasons=reasons,
        closed_at=stamp(tx.now),
    )
    tx.touch(project)["data"].update(no_progress_count=streak, stop_reason=reason)
    if (
        reason
        and task["data"]["state"] in ("ready", "pending")
        and not any(
            r["data"]["task_id"] == task["id"] and r["data"]["state"] in ("queued", "running")
            for r in tx.all("runs")
        )
    ):
        tx.touch(task)["data"].update(state="blocked", blocked_reason=reason)
    return row


def round_for(tx: Tx, task: dict, trigger: str):
    """Bounded no-work planning turn. For asynchronous execution use begin/settle."""
    return settle(tx, begin(tx, task, trigger))


def poll(tx: Tx, project_id=None) -> int:
    """Plan once per durable denial, never from a heartbeat or a prior proposal.

    Run this after scheduling. Capacity contention, live work, pending reviews and
    approval/settlement waits are not new planning decisions.
    """
    require(tx.actor["role"] == "K", "SCOPE_DENIED")
    if tx.system["data"]["paused"]:
        return 0
    rounds = {}
    for row in tx.all("_planning_rounds"):
        rounds.setdefault(row["data"]["lineage_id"], []).append(row["data"])
    changed = 0
    for task in tx.all("tasks"):
        data, meta = task["data"], task["meta"]
        pid = data["project_id"]
        if (project_id and project_id != pid) or data["state"] != "blocked" or data["stale"]:
            continue
        decision_id = data["decision_id"]
        if not decision_id or not meta.get("last_rejection") or not tx.scope_active(pid):
            continue
        decision = tx.get("decisions", decision_id)["data"]
        graph = tx.get("graphs", pid)["data"]
        if (
            data["blocked_reason"] != decision["reason"]
            or decision["chosen"]
            or decision["graph_revision"] != graph["revision"]
            or task["id"] not in graph["nodes"]
        ):
            continue
        trigger = "denied:" + decision_id
        history = rounds.setdefault(meta["lineage_id"], [])
        if any(not r["closed"] or r["trigger"] == trigger for r in history):
            continue
        agents = [
            a
            for a in tx.all("agents")
            if a["data"]["home_project_id"] == pid
            and (not data["assigned_agent_id"] or data["assigned_agent_id"] == a["id"])
        ]
        if not agents:
            continue
        limits = tx.get("agent_specs", agents[0]["data"]["current_spec_id"])["data"]["spec"]["limits"]
        if len(history) >= min(3, limits["max_iterations"], *(r["maximum"] for r in history)):
            continue
        history.append(round_for(tx, task, trigger)["data"])
        changed += 1
    return changed
