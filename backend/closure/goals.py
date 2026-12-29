"""Project DAGs, versioned obligations and the transition from one accepted task to the next."""

from collections import defaultdict
from copy import deepcopy
from heapq import heapify, heappop, heappush

from . import knowledge, planning
from .core import DomainError, Tx, digest, fail, parse, ref, require, stamp, uid

TERMINAL = {"failed", "cancelled", "succeeded"}


def topological(nodes, edges):
    """Kahn order with a concrete cycle witness for preview."""
    outgoing = {n: [] for n in nodes}
    inbound = {n: 0 for n in nodes}
    for source, target in edges:
        if source not in outgoing or target not in outgoing:
            raise ValueError("missing endpoint")
        outgoing[source].append(target)
        inbound[target] += 1
    ready = [n for n, d in inbound.items() if not d]
    heapify(ready)
    order = []
    while ready:
        n = heappop(ready)
        order.append(n)
        for dep in outgoing[n]:
            inbound[dep] -= 1
            if not inbound[dep]:
                heappush(ready, dep)
    if len(order) != len(nodes):
        parents = {target: source for source, target in edges if inbound[source] and inbound[target]}
        n = min(parents)
        cycle = []
        while n not in cycle:
            cycle.append(n)
            n = parents[n]
        raise ValueError(" → ".join([*cycle[cycle.index(n) :], n][::-1]))
    return order


def _edges(graph):
    return [(e["from_task_id"], e["to_task_id"]) for e in graph["edges"]]


def _mappings(graph):
    return {m["criterion_key"]: {r["task_id"] for r in m["targets"]} for m in graph["mappings"]}


def _checks(mapping, task_id):
    return sorted(key for key, targets in mapping.items() if task_id in targets)


def predecessors(tx, task):
    graph = tx.get("graphs", task["data"]["project_id"])["data"]
    return [tx.get("tasks", source) for source, target in _edges(graph) if target == task["id"]]


def current_proof(tx, task):
    data, meta = task["data"], task["meta"]
    if data["state"] != "succeeded" or data["stale"] or not meta.get("review_id"):
        return False
    graph = tx.get("graphs", data["project_id"])["data"]
    if meta.get("accepted_revision") != graph["revision"] or task["id"] not in graph["nodes"]:
        return False
    review = tx.get("reviews", meta["review_id"])["data"]
    req = review["request"]
    if (
        review["status"] != "pass"
        or req["task_id"] != task["id"]
        or req["criteria_version"] != graph["criteria_version"]
    ):
        return False
    snapshot = tx.get("snapshots", req["snapshot_id"])
    if not knowledge.fresh(tx, snapshot, equivalent=True):
        return False
    try:
        for material in [*req["evidence"], *review["evidence"]]:
            knowledge.raw_bytes(tx, material)
    except DomainError:
        return False
    return True


def eligible(tx, task):
    t = task["data"]
    graph = tx.get("graphs", t["project_id"])["data"]
    if t["stale"] or task["id"] not in graph["nodes"] or not tx.scope_active(t["project_id"]):
        return False
    m = tx.ancestors(t["project_id"])[1]["data"]
    if (
        graph["criteria_version"] != m["criteria_version"]
        or m["criteria_version"] != t["criteria_version"]
    ):
        return False
    if task["meta"].get("wait_for_delegation"):
        return False
    if task["meta"].get("release_child"):
        return True
    return all(current_proof(tx, p) for p in predecessors(tx, task))


def _state(tx, task, state, reason=None):
    t = task["data"]
    if t["state"] == state and t["blocked_reason"] == reason:
        return
    require(t["state"] not in TERMINAL, "INVALID_TRANSITION")
    tx.touch(task)["data"].update(state=state, blocked_reason=reason)
    if state == "ready":
        task["meta"]["ready_since"] = stamp(tx.now)


def _stop(tx, task, reason, *, cancel=False, stale=False):
    from . import execution, verification

    t = task["data"]
    if stale and not t["stale"]:
        tx.touch(task)["data"]["stale"] = True
        if delegation_id := task["meta"].get("delegation_id"):
            delegation = tx.get("delegations", delegation_id)
            if delegation["data"]["state"] == "waiting":
                tx.touch(delegation)["data"]["state"] = "blocked"
        for snap in tx.all("snapshots"):
            if snap["meta"]["task_id"] == task["id"] and not snap["data"]["stale"]:
                tx.touch(snap)["data"]["stale"] = True
                snap["meta"]["invalidated_at"] = stamp(tx.now)
                snap["meta"]["reason"] = reason
        for art in tx.all("artifacts"):
            if (
                art["data"]["run_id"]
                and tx.get("runs", art["data"]["run_id"])["data"]["task_id"] == task["id"]
            ):
                tx.private(art)["data"]["stale"] = True
        for proof in tx.all("_proofs"):
            if proof["data"]["task_id"] == task["id"] and not proof["data"].get("invalidated_at"):
                tx.touch(proof)["data"]["invalidated_at"] = stamp(tx.now)
    if t["state"] in TERMINAL:
        return
    for r in tx.all("runs"):
        if r["data"]["task_id"] == task["id"] and r["data"]["state"] in ("queued", "running"):
            execution.invalidate(tx, r)
    verification.invalidate(tx, task, reason)
    if cancel or stale:
        for point in tx.all("_points"):
            d = point["data"]
            if d.get("task_id") == task["id"] and not d.get("consumed_at"):
                tx.touch(point)["data"]["state"] = "cancelled"
        _retire_actions(tx, task)
    if t["state"] not in TERMINAL:
        _state(tx, task, "cancelled" if cancel else "blocked", None if cancel else reason)


def _retire_actions(tx, task):
    from . import effects

    related = {r["id"] for r in tx.all("runs") if r["data"]["task_id"] == task["id"]}
    for effect in tx.all("effects"):
        if (
            effect["meta"].get("proposed_run_id") not in related
            and effect["meta"].get("task_id") != task["id"]
        ):
            continue
        for approval in tx.all("approvals"):
            data = approval["data"]
            if data["intent_id"] == effect["id"] and data["status"] in ("pending", "approved"):
                effects._retire(tx, approval, "expired" if data["status"] == "pending" else "revoked")


def _tree_current(tx, task, seen):
    """Read through every dependency before the next invalidation sweep can run."""
    if task["id"] in seen:
        return seen[task["id"]]
    seen[task["id"]] = False
    if not current_proof(tx, task):
        return False
    parents = predecessors(tx, task)
    for material in task["data"]["required_inputs"]:
        if material["kind"] != "artifact":
            continue
        run_id = tx.get("artifacts", material["id"])["data"]["run_id"]
        if run_id:
            producer = tx.get("runs", run_id)["data"]["task_id"]
            parents.append(tx.get("tasks", producer))
    seen[task["id"]] = all(_tree_current(tx, parent, seen) for parent in parents)
    return seen[task["id"]]


def read_progress(tx: Tx, mission: dict) -> dict:
    """Project the Mission at this read instant without changing any stored resource."""
    m = mission["data"]
    tasks_by_key = defaultdict(list)
    pending = set()
    relevant = set()
    for obligation in m["obligations"]:
        if obligation["status"] == "released":
            continue
        k, pid = obligation["criterion_key"], obligation["project_id"]
        graph = tx.get("graphs", pid)["data"]
        mapped = _mappings(graph).get(k)
        if (
            obligation["status"] == "pending"
            or graph["criteria_version"] != m["criteria_version"]
            or not mapped
        ):
            pending.add(k)
        else:
            tasks_by_key[k].extend(tx.get("tasks", tid) for tid in mapped)
            relevant.add(pid)
    accepted, missing = [], []
    seen = {}
    for criterion in m["acceptance"]:
        key = criterion["key"]
        if key in pending or not tasks_by_key[key]:
            missing.append(key)
        elif all(
            _tree_current(tx, t, seen)
            and key in t["meta"].get("proofs", {})
            and (
                not t["meta"].get("work_id")
                or tx.get("applications", t["meta"]["work_id"])["meta"]["status"] == "accepted"
            )
            for t in tasks_by_key[key]
        ):
            accepted.append(key)
    unresolved = any(
        tx.project(r) in relevant and r["data"]["unresolved"] for r in tx.all("reconciliations")
    )
    pending_delivery = any(
        app["data"]["mission_id"] == mission["id"]
        and app["meta"].get("work")
        and app["meta"]["status"] in ("executing", "submitted")
        for app in tx.all("applications")
    )
    complete = (
        bool(accepted)
        and len(accepted) == len(m["acceptance"])
        and not unresolved
        and not pending_delivery
    )
    return m | {"accepted_keys": accepted, "unmapped_keys": missing, "complete": complete}


def _progress(tx, mission):
    result = read_progress(tx, mission)
    if result != mission["data"]:
        tx.touch(mission)["data"].update(result)


def _blackboard(tx, project, mission, nodes):
    pid = project["id"]
    board = tx.find("blackboard", pid)
    accepted = []
    for row in tx.all("knowledge_versions"):
        item = tx.get("knowledge", row["data"]["item_id"])
        if item["data"]["visibility"] not in ("project", "global"):
            continue
        try:
            knowledge.binding(tx, pid, ref(row))
        except DomainError:
            continue
        accepted.append(ref(row))
    data = {
        "project_id": pid,
        "goals": [ref(mission)],
        "blocked": [ref(n) for n in nodes if n["data"]["state"] == "blocked"],
        "accepted": accepted[-200:],
        "artifacts": [
            ref(a)
            for a in tx.all("artifacts")
            if a["data"]["project_id"] == pid and a["data"]["available"] and not a["data"]["stale"]
        ][-200:],
        "decisions": [ref(d) for d in tx.all("decisions") if tx.project(d) == pid][-200:],
    }
    if board is None:
        tx.add("blackboard", data, id=pid)
    elif board["data"] != data:
        tx.touch(board)["data"] = data


def _wake(tx, task):
    delegation_id = task["meta"].get("delegation_id")
    if not delegation_id:
        return
    delegation = tx.get("delegations", delegation_id)
    d = delegation["data"]
    if d["state"] == "cancelled":
        return
    child = tx.get("tasks", d["child_task_id"])
    c = child["data"]
    if c["stale"] or c["state"] in ("failed", "cancelled", "blocked"):
        if d["state"] == "waiting":
            tx.touch(delegation)["data"]["state"] = "blocked"
        if task["data"]["state"] not in TERMINAL:
            _state(tx, task, "blocked", "CHILD_BLOCKED")
    elif d["state"] in ("waiting", "blocked") and current_proof(tx, child):
        if task["data"]["blocked_reason"] in ("CHILD_BLOCKED", "AWAIT_CHILD"):
            _state(tx, task, "pending")
        if task["data"]["state"] == "pending":
            tx.touch(delegation)["data"]["state"] = "released"
            delegation["meta"]["released_at"] = stamp(tx.now)


def refresh(tx: Tx, project_id: str):
    """Before dispatch, aggregate or publication, walk the current DAG in dependency order."""
    project = tx.get("projects", project_id)
    mission = tx.get("missions", project["data"]["mission_id"])
    graph = tx.get("graphs", project_id)["data"]
    current = graph["criteria_version"] == mission["data"]["criteria_version"]
    nodes = [tx.get("tasks", n) for n in topological(graph["nodes"], _edges(graph))]
    if current:
        for task in nodes:
            data, meta = task["data"], task["meta"]
            if data["stale"] or data["state"] in ("failed", "cancelled"):
                continue
            stale = any(p["data"]["stale"] for p in predecessors(tx, task))
            if rid:=meta.get("retrieval_id"):
                from .facets import current as reading_current
                stale=stale or not reading_current(tx,tx.get("retrievals",rid))
            if data["state"] == "succeeded":
                stale = stale or not current_proof(tx, task)
            if not stale:
                try:
                    for material in data["required_inputs"]:
                        knowledge.binding(tx, project_id, material, agent_id=data["assigned_agent_id"])
                        knowledge.raw_bytes(tx, material)
                except DomainError:
                    stale = True
            if stale:
                _stop(tx, task, "SNAPSHOT_STALE", stale=True)
                continue
            _wake(tx, task)
            if data["state"] == "pending" and eligible(tx, task):
                if data["execution_rounds"] >= meta["max_attempts"] and not meta.get("recovery_point_id"):
                    _state(tx, task, "blocked", "ATTEMPT_LIMIT")
                else:
                    _state(tx, task, "ready")
    _progress(tx, mission)
    _blackboard(tx, project, mission, nodes)
    # Keep the owner's cross-project list synchronized with the detailed receipt.
    # A historical decision stays immutable even when current evidence expires.
    for app in tx.all("applications"):
        if app["data"]["project_id"] != project_id or not app["meta"].get("work"):
            continue
        prior = app["meta"]["status"]
        if prior == "stopped":
            continue
        latest = [tx.get("tasks", tid) for tid in app["meta"]["mapping"].values()]
        status = prior
        if any(t["data"]["stale"] or t["id"] not in graph["nodes"] for t in latest):
            status = "stale"
        elif app["meta"].get("uncertain") or any(
            t["data"]["state"] in ("failed", "cancelled", "blocked")
            and t["data"]["blocked_reason"] != "AWAIT_CHILD"
            for t in latest
        ):
            status = "blocked"
        if status != app["data"].get("delivery_state"):
            tx.touch(app)["data"]["delivery_state"] = status


def revise_mission(tx: Tx, mission_row: dict, old_criteria: list):
    mission = mission_row["data"]
    keys = {c["key"] for c in mission["acceptance"]}
    tx.touch(mission_row)
    old = mission["obligations"]
    history = mission_row["meta"].setdefault("criteria_history", [])
    history.append(
        {"version": mission["criteria_version"] - 1, "acceptance": old_criteria, "obligations": old}
    )
    mission["obligations"] = [
        {**ob, "status": "pending"}
        for ob in old
        if ob["criterion_key"] in keys and ob["status"] != "released"
    ]
    for p in tx.all("projects"):
        if p["data"]["mission_id"] != mission_row["id"]:
            continue
        graph = tx.get("graphs", p["id"])["data"]
        for task_id in graph["nodes"]:
            _stop(tx, tx.get("tasks", task_id), "CRITERIA_CHANGED", stale=True)
        refresh(tx, p["id"])


def _mapping_change(tx, mission, pid, entries, resolve, reason):
    m = mission["data"]
    keys = {c["key"] for c in m["acceptance"]}
    obligations = {(o["project_id"], o["criterion_key"]): o["status"] for o in m["obligations"]}
    mapped = {}
    seen = set()
    for entry in entries:
        k = entry["criterion_key"]
        require(k in keys and k not in seen)
        seen.add(k)
        if entry["targets"]:
            targets = {resolve(t) for t in entry["targets"]}
            require(len(targets) == len(entry["targets"]))
            mapped[k] = targets
            obligations[pid, k] = "mapped"
        else:
            require(tx.actor["role"] == "O", "SCOPE_DENIED")
            require(obligations.get((pid, k)) in ("pending", "mapped") and reason.strip())
            obligations[pid, k] = "released"
    require(
        all(k in seen for (p, k), state in obligations.items() if p == pid and state != "released"),
        "INVALID_INPUT",
        "不可遗漏责任，退回须显式声明空目标",
    )
    require(len(obligations) <= 10000)
    updated = [
        {"criterion_key": k, "project_id": p, "status": state}
        for (p, k), state in sorted(obligations.items())
    ]
    if updated != m["obligations"]:
        tx.touch(mission)["data"]["obligations"] = updated
    return mapped


def _task(tx, pid, spec, ident, criteria_version, parents, *, resume=False):
    keys = (
        "objective",
        "criteria",
        "priority",
        "deadline",
        "supersedes_id",
        "assigned_agent_id",
        "model_override_id",
        "required_inputs",
        "required_tool_ids",
    )
    data = {k: deepcopy(spec[k]) for k in keys}
    agent = data["assigned_agent_id"]
    if agent:
        owner = tx.get("agents", agent)
        require(owner["data"]["home_project_id"] == pid, "SCOPE_DENIED")
    for cap_id in data["required_tool_ids"]:
        require(tx.get("capabilities", cap_id)["data"]["kind"] == "tool")
    if data["model_override_id"]:
        require(tx.get("capabilities", data["model_override_id"])["data"]["kind"] == "model")
    hashes = []
    for material in data["required_inputs"]:
        knowledge.binding(tx, pid, material, agent_id=agent)
        hashes.append(knowledge.evidence(tx, material)["sha256"])
    fingerprint = planning.input_hash(hashes, [r["meta"]["input_hash"] for r in parents])
    previous = tx.get("tasks", spec["supersedes_id"]) if spec["supersedes_id"] else None
    lineage = previous["meta"]["lineage_id"] if previous else uid()
    unit = uid()
    rounds = 0
    maximum = min(spec["max_attempts"], 2)
    override = None
    if spec["new_input_confirmed"]:
        require(tx.actor["role"] == "O", "SCOPE_DENIED")
        require(previous and previous["meta"]["input_hash"] != fingerprint)
    if previous:
        previous_meta = previous["meta"]
        maximum = min(maximum, previous_meta["max_attempts"])
        require(previous["data"]["project_id"] == pid, "SCOPE_DENIED")
        known = [
            t
            for t in tx.all("tasks")
            if t["meta"]["lineage_id"] == lineage and t["meta"]["input_hash"] == fingerprint
        ]
        if not spec["new_input_confirmed"]:
            unit = previous_meta["work_unit_id"]
            if resume:
                fingerprint = previous_meta["input_hash"]
            override = previous_meta.get("override_run_id")
        elif known:
            unit = known[-1]["meta"]["work_unit_id"]
        rounds = max(
            (t["data"]["execution_rounds"] for t in tx.all("tasks") if t["meta"]["work_unit_id"] == unit),
            default=0,
        )
    iteration = previous["data"]["iteration"] if previous else 0
    data.update(
        project_id=pid,
        criteria_version=criteria_version,
        state="pending",
        blocked_reason=None,
        stale=False,
        attempts=0,
        iteration=iteration,
        execution_rounds=rounds,
        decision_id=None,
    )
    return tx.add(
        "tasks",
        data,
        {
            "lineage_id": lineage,
            "work_unit_id": unit,
            "input_hash": fingerprint,
            "max_attempts": maximum,
            "ready_since": None,
            "override_run_id": override,
            "recovery_point_id": None,
            "confirmed_by": tx.actor["id"] if spec["new_input_confirmed"] else None,
            "created_revision": tx.get("projects", pid)["data"]["graph_revision"] + 1,
        },
        id=ident,
    )


def _put_graph(tx, project, revision, criteria_version, order, edges, mapping, reason):
    pid = project["id"]
    graph = tx.get("graphs", pid)
    if graph["data"]["revision"]:
        tx.add("_graph_history", deepcopy(graph["data"]), deepcopy(graph["meta"]))
    tx.touch(graph)["data"] = {
        "project_id": pid,
        "revision": revision,
        "criteria_version": criteria_version,
        "nodes": order,
        "edges": [{"from_task_id": src, "to_task_id": dst} for src, dst in sorted(edges)],
        "mappings": [
            {"criterion_key": k, "targets": [{"task_id": i} for i in sorted(targets)]}
            for k, targets in sorted(mapping.items())
            if targets
        ],
    }
    graph["meta"] = {"reason": reason, "actor_id": tx.actor["id"]}
    tx.touch(project)["data"]["graph_revision"] = revision


def _idle_except(tx, pid, run):
    for other in tx.all("runs"):
        if tx.project(other) == pid and other["id"] != run["id"]:
            require(
                other["data"]["state"] not in ("queued", "running"), "STALE_VERSION", "项目有其他在途执行"
            )
    for task in tx.all("tasks"):
        if task["data"]["project_id"] != pid:
            continue
        require(
            task["data"]["state"] != "verifying" and not task["meta"].get("verification_job_id"),
            "STALE_VERSION",
            "项目有待审工作",
        )
        if point_id := task["meta"].get("recovery_point_id"):
            pt = tx.get("_points", point_id)["data"]
            require(
                pt.get("consumed_at") or pt.get("state") in ("cancelled", "consumed"),
                "STALE_VERSION",
                "已有待恢复工作",
            )


def _carry(tx, task, revision):
    meta = task["meta"]
    require(current_proof(tx, task), "SNAPSHOT_STALE", "当前成果缺乏有效证明，请建立后继")
    association = {
        "source_revision": meta["accepted_revision"],
        "revision": revision,
        "task_id": task["id"],
        "review_id": meta["review_id"],
        "manifest_hash": tx.get("reviews", meta["review_id"])["data"]["request"]["manifest_hash"],
        "dependencies": sorted((r["id"], r["meta"]["review_id"]) for r in predecessors(tx, task)),
    }
    tx.add("_equivalence", association | {"equivalence_hash": digest(association)})
    for k, ident in list(meta.get("proofs", {}).items()):
        source = tx.get("_proofs", ident)
        require(not source["data"].get("invalidated_at"), "SNAPSHOT_STALE")
        proof = tx.add(
            "_proofs", deepcopy(source["data"]) | {"source_proof_id": ident, "graph_revision": revision}
        )
        meta["proofs"][k] = proof["id"]
    meta["accepted_revision"] = revision
    tx.private(task)


def _revise(tx, p, expected, *, delegating=False):
    from . import execution

    pid = p["project_id"]
    project = tx.get("projects", pid)
    if not delegating:
        tx.check_version(project, expected)
    require(tx.scope_active(pid), "SCOPE_DENIED")
    mission = tx.get("missions", project["data"]["mission_id"])
    graph = tx.get("graphs", pid)["data"]
    version = p["criteria_version"]
    require(
        project["data"]["graph_revision"] == p["base_revision"] == graph["revision"]
        and mission["data"]["criteria_version"] == version,
        "STALE_VERSION",
    )
    old = set(graph["nodes"])
    edges = set(_edges(graph))
    before = _mappings(graph)
    remove = set(p["remove_task_ids"])
    require(remove <= old)
    removed_edges = set()
    for pair in p["remove_edges"]:
        edge = (pair["from"].get("task_id"), pair["to"].get("task_id"))
        require(edge in edges)
        edges.remove(edge)
        removed_edges.add(edge)
    require(not any(src in remove or dst in remove for src, dst in edges))
    previous = set()
    retired = deepcopy(project["meta"].get("retired_responsibilities", {}))
    held = {tid for targets in retired.values() for tid in targets}
    added = {}
    for spec in p["add_tasks"]:
        name = spec["client_ref"]
        require(name not in tx.id_map)
        target = spec["supersedes_id"]
        if target:
            restoring = target in held and tx.actor["role"] == "O" and target not in old
            require((target in remove or restoring) and target not in previous)
            previous.add(target)
        ident = uid()
        tx.id_map[name] = ident
        added[ident] = spec
    retained = old - remove
    nodes = retained | added.keys()
    require(len(nodes) <= 100, "SPAWN_LIMIT", "任务图超过节点上限")

    def resolve(node):
        if "client_ref" in node:
            require(node["client_ref"] in tx.id_map)
            return tx.id_map[node["client_ref"]]
        require(node["task_id"] in retained)
        return node["task_id"]

    for pair in p["add_edges"]:
        edge = (resolve(pair["from"]), resolve(pair["to"]))
        require(edge not in edges)
        require(edge[0] != edge[1], "GRAPH_CYCLE")
        edges.add(edge)
    try:
        order = topological(nodes, edges)
    except ValueError as err:
        reverse = {ident: name for name, ident in tx.id_map.items()}
        message = str(err)
        for ident, name in reverse.items():
            message = message.replace(ident, name)
        fail("GRAPH_CYCLE", message)
    mapping = _mapping_change(tx, mission, pid, p["mappings"], resolve, p["reason"])
    # A graph editor may add disjoint work. Removing, remapping or attaching
    # inputs to an authorized job requires an explicit new owner decision.
    for ident in old:
        prior = tx.get("tasks", ident)
        work_id = prior["meta"].get("work_id")
        if not work_id or ident in getattr(tx, "returning_tasks", ()):
            continue
        app = tx.get("applications", work_id)
        if app["meta"]["status"] in ("stopped", "accepted"):
            continue
        require(
            ident in retained
            and {a for a, b in _edges(graph) if b == ident} == {a for a, b in edges if b == ident}
            and _checks(before, ident) == _checks(mapping, ident),
            "APPROVAL_STALE",
            "不能在已授权的团队中替换任务、前置材料或验收责任。请退回返工或重新送审。",
        )
    revision = graph["revision"] + 1
    run = None
    if tx.actor["role"] == "R" and not delegating:
        run = tx.get("runs", tx.actor["run_id"])
        execution.validate(tx, run)
        tid = run["data"]["task_id"]
        _idle_except(tx, pid, run)
        require(
            remove == {tid}
            and not _checks(before, tid)
            and added
            and before == mapping
            and not any(a == tid for a, b in _edges(graph))
            and not previous,
            "SCOPE_DENIED",
        )
        require(
            all(src not in added or dst in added for src, dst in edges)
            and not any(
                src in retained and dst in retained and (src, dst) not in _edges(graph)
                for src, dst in edges
            )
            and all(dst == tid for _, dst in removed_edges),
            "SCOPE_DENIED",
        )
        require(
            any(
                g["data"]["scope"] == {"kind": "task", "id": tid}
                and g["data"]["principal_id"] == run["data"]["agent_id"]
                and not g["data"]["revoked_at"]
                and "graph.revise" in g["data"]["actions"]
                and (not g["data"]["expires_at"] or parse(g["data"]["expires_at"]) > tx.now)
                for g in tx.all("grants")
            ),
            "SCOPE_DENIED",
        )
    # A release changes the denominator's assignments, never the history of an executed delivery.
    # This also covers a release and a re-assignment submitted in separate transactions.
    for key, old_ids in before.items():
        for obsolete in sorted(old_ids & remove):
            prior = tx.get("tasks", obsolete)["data"]
            if prior["execution_rounds"] or prior["iteration"]:
                retired.setdefault(key, []).append(obsolete)
    restored = set()
    for key, inactive in list(retired.items()):
        fresh = mapping.get(key, set()) - before.get(key, set())
        if not fresh:
            continue
        successors = {added[i]["supersedes_id"] for i in fresh if i in added}
        require(set(inactive) <= successors, "INVALID_INPUT", "已执行节点须由同一责任项的后继承接")
        restored.update(inactive)
        del retired[key]
    require((previous & held) <= restored, "INVALID_INPUT", "已退回的节点须恢复原责任")
    project["meta"]["retired_responsibilities"] = retired
    # An additive revision cannot invalidate the inputs or queue position of an
    # unchanged task. An edge into an existing node is a revision, not an append.
    append_only = (
        bool(added)
        and not remove
        and not removed_edges
        and not previous
        and all(dst in added for _, dst in edges - set(_edges(graph)))
        and all(_checks(before, tid) == _checks(mapping, tid) for tid in retained)
    )
    for ident in order:
        incoming = {a for a, b in edges if b == ident}
        if ident in added:
            _task(
                tx,
                pid,
                added[ident],
                ident,
                version,
                [tx.get("tasks", i) for i in incoming],
                resume=delegating and bool(added[ident]["supersedes_id"]),
            )
            continue
        task = tx.get("tasks", ident)
        data = task["data"]
        same_dependencies = incoming == {a for a, b in _edges(graph) if b == ident}
        same_checks = _checks(before, ident) == _checks(mapping, ident)
        if data["state"] == "succeeded":
            require(
                same_dependencies and same_checks and version == data["criteria_version"],
                "SNAPSHOT_STALE",
            )
            _carry(tx, task, revision)
        else:
            require(data["criteria_version"] == version and not data["stale"], "SNAPSHOT_STALE")
            if (
                append_only
                and data["state"] in ("ready", "pending")
                and not task["meta"].get("recovery_point_id")
            ):
                continue
            if data["execution_rounds"]:
                require(same_dependencies and same_checks, "INVALID_INPUT", "改动已执行节点须建后继")
            if data["state"] in ("ready", "running", "verifying") or task["meta"].get(
                "recovery_point_id"
            ):
                _stop(tx, task, "GRAPH_CHANGED")
                if data["state"] == "blocked" and not data["execution_rounds"]:
                    _state(tx, task, "pending")
            if not data["execution_rounds"]:
                fingerprints = [tx.get("tasks", source)["meta"]["input_hash"] for source in incoming]
                hashes = [knowledge.evidence(tx, r)["sha256"] for r in data["required_inputs"]]
                task["meta"]["input_hash"] = planning.input_hash(hashes, fingerprints)
                tx.private(task)
    for ident in remove:
        if delegating:
            continue
        task = tx.get("tasks", ident)
        if run:
            execution.stop(tx, run, "planning_handoff")
        _stop(tx, task, "TASK_REPLACED", cancel=True)
        for d in tx.all("delegations"):
            if ident in (d["data"]["child_task_id"], d["data"]["resume_task_id"]) and d["data"][
                "state"
            ] in ("waiting", "blocked"):
                tx.touch(d)["data"]["state"] = "cancelled"
    _put_graph(tx, project, revision, version, order, edges, mapping, p["reason"])
    if not delegating:
        refresh(tx, pid)
    return project


def _delegate(tx, p, expected):
    from . import budget, execution

    require(tx.actor["role"] == "R", "SCOPE_DENIED")
    run = tx.get("runs", tx.actor["run_id"])
    execution.validate(tx, run)
    parent = tx.get("tasks", p["parent_task_id"])
    tx.check_version(parent, expected)
    pid = parent["data"]["project_id"]
    require(run["data"]["task_id"] == parent["id"] and parent["data"]["state"] == "running", "LEASE_LOST")
    _idle_except(tx, pid, run)
    child_spec, resume = p["child_spec"], p["resume_spec"]
    assignment = p["assignment"]
    require(child_spec["assigned_agent_id"] == assignment and resume["supersedes_id"] == parent["id"])
    require(not child_spec["supersedes_id"] and child_spec["client_ref"] != resume["client_ref"])
    require(
        all(
            resume[k] == parent["data"][k]
            for k in (
                "objective",
                "criteria",
                "required_inputs",
                "required_tool_ids",
                "deadline",
                "priority",
                "model_override_id",
            )
        )
    )
    require(resume["max_attempts"] <= parent["meta"]["max_attempts"])
    require(resume["assigned_agent_id"] in (None, run["data"]["agent_id"]))
    agent = tx.get("agents", run["data"]["agent_id"])
    child = tx.get("agents", assignment)
    require(
        child["data"]["parent_id"] == agent["id"] and child["data"]["state"] == "ready", "SCOPE_DENIED"
    )
    require(tx.allowed(child["id"], pid, "runtime.execute"), "SCOPE_DENIED")
    graph = tx.get("graphs", pid)["data"]
    c = {"client_ref": child_spec["client_ref"]}
    r = {"client_ref": resume["client_ref"]}
    add_edges = [{"from": c, "to": r}]
    remove_edges = []
    for a, b in _edges(graph):
        if parent["id"] in (a, b):
            remove_edges.append({"from": {"task_id": a}, "to": {"task_id": b}})
            add_edges.append(
                {
                    "from": r if a == parent["id"] else {"task_id": a},
                    "to": c if b == parent["id"] else {"task_id": b},
                }
            )
    mappings = [
        {"criterion_key": k, "targets": [r if t == parent["id"] else {"task_id": t} for t in sorted(ids)]}
        for k, ids in _mappings(graph).items()
    ]
    proposal = {
        "project_id": pid,
        "criteria_version": p["criteria_version"],
        "base_revision": p["base_revision"],
        "add_tasks": [child_spec, resume | {"assigned_agent_id": agent["id"]}],
        "remove_task_ids": [parent["id"]],
        "add_edges": add_edges,
        "remove_edges": remove_edges,
        "mappings": mappings,
        "reason": p["reason"],
    }
    _revise(tx, proposal, None, delegating=True)
    child_task = tx.get("tasks", tx.id_map[c["client_ref"]])
    resume_task = tx.get("tasks", tx.id_map[r["client_ref"]])
    budget.delegate(tx, agent, child, child_task, p["allocations"])
    execution.yield_run(tx, run, "delegate")
    _state(tx, parent, "cancelled")
    point = execution.point(tx, run, resume_task, "delegate")
    delegation = tx.add(
        "delegations",
        {
            "parent_task_id": parent["id"],
            "parent_run_id": run["id"],
            "child_task_id": child_task["id"],
            "resume_task_id": resume_task["id"],
            "state": "waiting",
        },
        {"project_id": pid, "graph_revision": graph["revision"] + 1, "point_id": point},
    )
    resume_task["meta"]["delegation_id"] = delegation["id"]
    tx.private(resume_task)
    refresh(tx, pid)
    return parent


def _control(tx, p, expected):
    from . import execution

    task = tx.get("tasks", p["task_id"])
    tx.check_version(task, expected)
    data = task["data"]
    require(data["state"] not in TERMINAL, "INVALID_TRANSITION")
    if p["action"] == "retry":
        require(
            data["state"] == "blocked"
            and not data["stale"]
            and data["blocked_reason"]
            not in {
                "CHILD_BLOCKED",
                "ATTEMPT_LIMIT",
                "NO_PROGRESS",
                "PLANNING_LIMIT",
                "NO_INDEPENDENT_REVIEWER",
            },
            "INVALID_TRANSITION",
        )
        require(
            not any(
                r["data"]["task_id"] == task["id"]
                and (
                    r["data"]["state"] in ("running", "queued")
                    or (
                        r["data"]["case_id"]
                        and tx.get("reconciliations", r["data"]["case_id"])["data"]["unresolved"]
                    )
                )
                for r in tx.all("runs")
            ),
            "INVALID_TRANSITION",
        )
        if point_id := task["meta"].get("recovery_point_id"):
            point = tx.get("_points", point_id)
            source = tx.get("runs", point["data"]["source_run_id"])
            execution.check_point(tx, task, point, source["meta"]["limits"])
        for effect in tx.all("effects"):
            if effect["meta"]["lineage_id"] == task["meta"]["lineage_id"]:
                status = effect["data"]["status"]["state"]
                if status != "confirmed":
                    require(
                        status == "approved" and point_id and point["data"]["intent_id"] == effect["id"],
                        "EFFECT_UNKNOWN",
                    )
        _state(tx, task, "pending")
    else:
        _stop(tx, task, "MANUAL_BLOCK", cancel=p["action"] == "cancel")
    refresh(tx, data["project_id"])
    return task


def command(tx: Tx, name: str, p: dict, expected: int | None):
    if name == "task.control":
        return _control(tx, p, expected)
    if name == "task.delegate":
        return _delegate(tx, p, expected)
    require(name == "graph.revise")
    return _revise(tx, p, expected)
