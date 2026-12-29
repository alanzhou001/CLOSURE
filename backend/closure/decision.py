"""One authoritative admission path for work, dispatch, and resume segments."""

from collections import Counter
from copy import deepcopy

from . import budget
from .core import DomainError, Tx, digest, parse, require, stamp, uid

ACTIVE = ("queued", "running")


def score(priority, waiting, now, deadline):
    waiting = max(0, int(waiting))
    deadline_bonus = 10 if deadline and 0 < (deadline - now).total_seconds() <= 86400 else 0
    points = 600 * (priority + deadline_bonus) + min(waiting, 12000)
    return {
        "priority": priority,
        "wait_bonus": min(waiting, 12000) / 600,
        "deadline_bonus": deadline_bonus,
        "eligible_wait_seconds": waiting,
        "score600": points,
        "score": points / 600,
    }


def _deadline(tx, task):
    project = tx.get("projects", task["data"]["project_id"])
    mission = tx.get("missions", project["data"]["mission_id"])
    return min(
        (parse(t) for t in (task["data"]["deadline"], mission["data"]["deadline"]) if t), default=None
    )


def live_worker(worker, now, project_id, runtime_id, trust_class):
    w = worker["data"]
    return (
        worker["meta"].get("bound")
        and w["enabled"]
        and w["trust_class"] == trust_class
        and parse(w["expires_at"]) > now
        and project_id in w["project_ids"]
        and runtime_id in w["runtime_ids"]
    )


def capability(tx, ident, kind):
    row = tx.get("capabilities", ident)
    data = row["data"]
    require(
        data["kind"] == kind
        and data["enabled"]
        and (
            data["mode"] == "simulated"
            or (data["mode"] == "managed" and tx.settings.m4 and row["meta"].get("commission"))
            or (tx.system["data"]["phase"] in ("M2", "M3") and kind in ("runtime", "model"))
        ),
        "SCOPE_DENIED",
    )
    return row


def _runtime(tx, runtime_id, model_id=None):
    runtime = capability(tx, runtime_id, "runtime")
    if runtime["data"]["mode"] == "live":
        from .live import runtime_check

        runtime_check(tx, runtime, model_id)
    probe = runtime["data"]["probe"]
    require(
        probe
        and probe["available"]
        and probe["runtime_id"] == runtime_id
        and probe["structured_output"]
        and "calls" in probe["usage_units"]
        and probe["revision"] == runtime["data"]["revision"]
        and (not runtime["meta"].get("probe_until") or parse(runtime["meta"]["probe_until"]) > tx.now)
        and (not model_id or model_id in probe["model_ids"]),
        "SCOPE_DENIED",
        "Runtime probe invalid",
    )
    return runtime


def _permission(tx, agent, task, action, capability_id):
    require(
        tx.allowed(agent["id"], task["data"]["project_id"], action, capability_id, task["id"]),
        "SCOPE_DENIED",
        action,
    )


def _authorized_agent(tx, agent):
    parent = None
    for ancestor in budget._agents(tx, agent):
        data = ancestor["data"]
        require(
            tx.participating(ancestor["id"])
            and data["state"] == "ready"
            and (not data["expires_at"] or parse(data["expires_at"]) > tx.now),
            "SCOPE_DENIED",
            "Inactive identity",
        )
        spec = tx.get("agent_specs", data["current_spec_id"])["data"]["spec"]
        if parent:
            require(
                all(
                    set(spec[key]) <= set(parent[key])
                    for key in ("tool_ids", "skill_ids", "context_scope_ids")
                )
                and spec["runtime_id"] == parent["runtime_id"]
                and spec["policy_id"] == parent["policy_id"]
                and {spec["model_id"], *spec["fallback_model_ids"]}
                <= {parent["model_id"], *parent["fallback_model_ids"]}
                and all(limit <= parent["limits"][key] for key, limit in spec["limits"].items())
                and parent["limits"]["max_depth"] >= agent["data"]["depth"],
                "SCOPE_DENIED",
                "Parent specification was narrowed",
            )
        parent = spec


def _revisions(tx, spec, model_id, tools):
    pairs = [("runtime", spec["runtime_id"]), ("policy", spec["policy_id"])]
    pairs += [("skill", i) for i in spec["skill_ids"]] + [("tool", i) for i in tools]
    if model_id:
        pairs.append(("model", model_id))
    return {ident: capability(tx, ident, kind)["data"]["revision"] for kind, ident in pairs}


def _tools(tx, agent, task, spec, required):
    require(set(required) <= set(spec["tool_ids"]), "SCOPE_DENIED", "Missing tool")
    result = []
    for tool_id in spec["tool_ids"]:
        item = tx.find("capabilities", tool_id)
        if (
            item
            and item["data"]["enabled"]
            and tx.allowed(agent["id"], task["data"]["project_id"], "tool.invoke", tool_id, task["id"])
        ):
            result.append(tool_id)
    require(set(required) <= set(result), "SCOPE_DENIED", "Missing tool grant")
    return sorted(result)


def validate_binding(tx, run):
    """Re-evaluate the frozen policy and input identities without silently rebinding a Run."""
    from . import knowledge

    data, meta = run["data"], run["meta"]
    task = tx.get("tasks", data["task_id"])
    project = tx.get("projects", task["data"]["project_id"])
    graph = tx.get("graphs", project["id"])["data"]
    require(
        tx.scope_active(project["id"])
        and task["id"] in graph["nodes"]
        and not task["data"]["stale"]
        and graph["revision"] == meta["graph_revision"]
        and meta["policy_version"] == meta["revisions"][meta["binding"]["policy_id"]],
        "SNAPSHOT_STALE",
    )
    snap = tx.get("snapshots", data["snapshot_id"])
    require(
        knowledge.fresh(tx, snap)
        and snap["data"]["manifest_hash"] == meta["binding"]["input_manifest_hash"],
        "SNAPSHOT_STALE",
    )
    agent = tx.get("agents", meta["principal_agent_id"])
    _authorized_agent(tx, agent)
    if meta.get("mode") == "managed":
        from . import teamwork

        teamwork.authorize(tx, task, agent["id"], data["model_id"])
        require(
            not data["worker_id"] or data["worker_id"] == task["meta"]["assignment"]["worker_id"],
            "SCOPE_DENIED",
        )
    original = tx.get("agent_specs", meta["principal_spec_id"])["data"]["spec"]
    current = tx.get("agent_specs", agent["data"]["current_spec_id"])["data"]["spec"]
    require(
        original["policy_id"] == current["policy_id"]
        and original["runtime_id"] == current["runtime_id"]
        and set(original["context_scope_ids"]) <= set(current["context_scope_ids"])
        and set(original["skill_ids"]) <= set(current["skill_ids"])
        and all(value <= current["limits"][key] for key, value in meta["limits"].items()),
        "SCOPE_DENIED",
    )
    _permission(tx, agent, task, "runtime.execute", original["runtime_id"])
    _runtime(tx, data["runtime_id"], data["model_id"])
    for cap_id, revision in meta["revisions"].items():
        cap = tx.get("capabilities", cap_id)["data"]
        require(
            cap["revision"] == revision
            and cap["enabled"]
            and cap["mode"]
            == (
                meta.get("mode", "simulated")
                if cap["kind"] in {"model", "runtime"}
                or (cap["kind"] == "tool" and meta.get("mode") == "managed")
                else "simulated"
            ),
            "STALE_VERSION",
        )
    if data["model_id"]:
        require(
            data["model_id"] in {current["model_id"], *current["fallback_model_ids"]}
            or task["meta"].get("override_run_id") == run["id"],
            "SCOPE_DENIED",
        )
        _permission(tx, agent, task, "model.invoke", data["model_id"])
    for tool in meta["binding"]["tool_bindings"]:
        require(tool["tool_id"] in current["tool_ids"], "SCOPE_DENIED")
        _permission(tx, agent, task, "tool.invoke", tool["tool_id"])


def _evaluation(tx, task, agent, model_id, point, metrics, load, *, inspect_only=False):
    from . import effects, execution, knowledge

    data = task["data"]
    project_id = data["project_id"]
    spec_row = tx.get("agent_specs", agent["data"]["current_spec_id"])
    spec = spec_row["data"]["spec"]
    limits = deepcopy(spec["limits"])
    segment = point["data"]["kind"] if point else "work"
    dispatch = segment == "dispatch"
    selected = {
        "task_id": task["id"],
        "agent_id": None if dispatch else agent["id"],
        "spec_id": None if dispatch else spec_row["id"],
        "runtime_id": spec["runtime_id"],
        "model_id": model_id,
        "snapshot_id": None,
        "estimate": [],
        "exclusion_reasons": [],
        "required_tool_ids": data["required_tool_ids"],
        **metrics,
    }
    details = {}
    try:
        from .recovery import guard_scope

        guard_scope(tx, project_id)
        require(
            not any(
                e["meta"]["lineage_id"] == task["meta"]["lineage_id"]
                and e["data"]["status"]["state"] in ("dispatching", "unknown")
                for e in tx.all("effects")
            ),
            "EFFECT_UNKNOWN",
        )
        _authorized_agent(tx, agent)
        _permission(tx, agent, task, "runtime.execute", spec["runtime_id"])
        runtime = _runtime(tx, spec["runtime_id"], model_id)
        if runtime["data"]["mode"] == "managed":
            from . import teamwork

            require(
                task["meta"].get("work_id")
                and not dispatch
                and (
                    not point
                    or (point["data"]["reason"] == "delegate" and task["meta"].get("delegation_id"))
                ),
                "SCOPE_DENIED",
            )
            teamwork.authorize(tx, task, agent["id"], model_id, admit=True)
        else:
            require(not task["meta"].get("work_id"), "SCOPE_DENIED")
        cap = 7 if runtime["meta"]["config_ref"] == "simulator.batch7" else 1
        if dispatch:
            effect = tx.get("effects", point["data"]["intent_id"])
            approval = effects.eligible(tx, effect)
            selected["required_tool_ids"] = [approval["data"]["object"]["action"]["tool_id"]]
            tools = selected["required_tool_ids"]
            require(runtime["data"]["probe"]["tool_calls"], "SCOPE_DENIED")
            require(agent["id"] == effect["meta"]["agent_id"], "SCOPE_DENIED")
            snap = tx.get("snapshots", effect["meta"]["snapshot_id"])
            require(knowledge.fresh(tx, snap), "SNAPSHOT_STALE")
            cap = 1
        else:
            if point:
                require(runtime["data"]["probe"]["can_resume"], "SCOPE_DENIED")
            if model_id:
                _permission(tx, agent, task, "model.invoke", model_id)
            tools = _tools(tx, agent, task, spec, data["required_tool_ids"])
            if tools:
                require(runtime["data"]["probe"]["tool_calls"], "SCOPE_DENIED")
            snap = None
        revisions = _revisions(tx, spec, model_id, tools)
        selected["estimate"] = [{"unit": "calls", "amount": cap}]
        require(
            any(
                ("task_ids" not in w["meta"] or task["id"] in w["meta"]["task_ids"])
                and (
                    not task["meta"].get("assignment")
                    or task["meta"]["assignment"]["worker_id"] == w["id"]
                )
                and live_worker(
                    w, tx.now, project_id, spec["runtime_id"], "gateway" if dispatch else "business"
                )
                for w in tx.all("workers")
            ),
            "CAPACITY_BUSY",
            "No registered Worker",
        )
        if not dispatch:
            require(load[agent["id"]] < limits["max_concurrency"], "CAPACITY_BUSY")
        if not point:
            require(
                data["execution_rounds"] < min(limits["max_attempts"], task["meta"]["max_attempts"]),
                "NO_PROGRESS",
            )
        else:
            execution.check_point(tx, task, point, limits)
        mode = runtime["data"]["mode"]
        if mode == "live":
            from .verification import CALCULATION
            from .gateway import capacity

            provider = tx.get("capabilities", model_id)["meta"]["config_ref"].split(".")[1]
            capacity(tx, tx.settings.permits[provider])
            require(not dispatch and not tools and set(data["criteria"]) <= CALCULATION, "SCOPE_DENIED")
        budget.check(
            tx,
            task,
            agent,
            selected["estimate"],
            high_risk=dispatch or mode in ("managed", "live"),
            mode="simulated" if mode == "managed" else mode,
        )
        if snap is None:
            snap = knowledge.snapshot(tx, task, agent, spec_row, inspect_only=inspect_only)
        selected["snapshot_id"] = snap["id"]
        details = {
            "snap": snap,
            "spec": spec,
            "spec_row": spec_row,
            "limits": limits,
            "agent": agent,
            "revisions": revisions,
            "tools": tools,
            "segment": segment,
            "point": point,
        }
    except DomainError as e:
        selected["exclusion_reasons"].append(e.code)
    return selected, details


def _candidates(tx, task, metrics, active):
    data = task["data"]
    point_id = task["meta"].get("recovery_point_id")
    point = tx.get("_points", point_id) if point_id else None
    assigned = data["assigned_agent_id"]
    if point and point["data"]["kind"] == "dispatch":
        assigned = tx.get("effects", point["data"]["intent_id"])["meta"]["agent_id"]
    load = Counter(r["data"]["agent_id"] for r in active)
    options, feasible, ranks = [], [], []
    for agent in sorted(tx.all("agents"), key=lambda r: r["id"]):
        if not assigned and agent["meta"].get("assigned_only"):
            continue
        if (assigned and assigned != agent["id"]) or (
            not assigned and agent["data"]["home_project_id"] != data["project_id"]
        ):
            continue
        spec = tx.get("agent_specs", agent["data"]["current_spec_id"])["data"]["spec"]
        override = data["model_override_id"] if not task["meta"].get("override_run_id") else None
        models = [override] if override else [spec["model_id"], *spec["fallback_model_ids"]]
        if point and point["data"]["kind"] == "dispatch":
            models = [None]
        preferred = None
        for i, model in enumerate(dict.fromkeys(models)):
            candidate, details = _evaluation(tx, task, agent, model, point, metrics, load)
            options.append(candidate)
            ranks.append(None)
            if details and preferred is None:
                rank = (
                    -len(details["tools"]),
                    -(spec["limits"]["max_concurrency"] - load[agent["id"]]),
                    i,
                    agent["id"],
                    candidate["runtime_id"],
                    model or "",
                )
                preferred = (rank, candidate, details)
                ranks[-1] = list(rank)
        if preferred:
            feasible.append(preferred)
    if len(options) > 2000:
        return [], None, None, "CANDIDATE_LIMIT", []
    if not feasible:
        return (
            options,
            None,
            None,
            "NO_CANDIDATE" if not options else options[0]["exclusion_reasons"][0],
            ranks,
        )
    _, winner, details = min(feasible, key=lambda v: v[0])
    if tx.system["data"]["phase"] == "M3":
        from . import policy

        winner, audit = policy.route(tx, options, ranks, active, data["project_id"])
        details = next(v for _, candidate, v in feasible if candidate is winner)
        details["routing"] = audit
    return options, winner, details, "ADMITTED", ranks


def _admit(tx, task, candidate, details, decision):
    from . import effects

    dispatch = details["segment"] == "dispatch"
    sn = details["snap"]
    point = details["point"]
    spec = details["spec"]
    revisions = details["revisions"]
    spec_row = details["spec_row"]
    data = task["data"]
    model = candidate["model_id"]
    checkpoints = [] if dispatch or not point else point["data"]["checkpoint_refs"]
    binding = {
        "spec": None if dispatch else deepcopy(spec),
        "agent_spec_revision": None if dispatch else spec_row["data"]["revision"],
        "runtime_revision": revisions[spec["runtime_id"]],
        "model_revision": revisions.get(model),
        "policy_id": spec["policy_id"],
        "skill_revisions": []
        if dispatch
        else [{"skill_id": s, "revision": revisions[s]} for s in spec["skill_ids"]],
        "tool_bindings": [
            {"tool_id": i, "tool_revision": revisions[i], "params_schema_id": None}
            for i in details["tools"]
        ],
        "cost_caps": candidate["estimate"],
        "input_manifest_hash": sn["data"]["manifest_hash"],
        "checkpoint_refs": checkpoints,
    }
    ident = point["data"]["intent_id"] if dispatch else None
    status = effects.action_status(tx, task, ident)
    data["attempts"] += 1
    data["decision_id"] = decision["id"]
    task["meta"]["ready_since"] = None
    task["meta"]["eligible_wait_seconds"] = candidate["eligible_wait_seconds"]
    tx.touch(task)
    row = tx.add(
        "runs",
        {
            "task_id": task["id"],
            "worker_id": None,
            "agent_id": candidate["agent_id"],
            "spec_id": candidate["spec_id"],
            "decision_id": decision["id"],
            "attempt": data["attempts"],
            "execution_round_id": point["data"]["execution_round_id"] if point else None,
            "runtime_id": candidate["runtime_id"],
            "model_id": model,
            "snapshot_id": sn["id"],
            "state": "queued",
            "fence": 0,
            "lease_until": None,
            "usage": [],
            "stop_requested": False,
            "result_refs": [],
            "error_code": None,
            "case_id": None,
            "segment_kind": details["segment"],
            "dispatch_intent_id": ident,
            "recovery_point_id": point["id"] if point else None,
        },
        {
            "project_id": data["project_id"],
            "principal_agent_id": details["agent"]["id"],
            "mode": tx.get("capabilities", candidate["runtime_id"])["data"]["mode"],
            "principal_spec_id": spec_row["id"],
            "execution_epoch": tx.system["data"]["execution_epoch"],
            "limits": details["limits"],
            "actions": status,
            "binding": binding,
            "checkpoint_refs": checkpoints,
            "graph_revision": sn["data"]["graph_revision"],
            "policy_version": sn["data"]["policy_version"],
            "revisions": revisions,
            "cost_caps": candidate["estimate"],
            "token_epoch": 0,
        },
    )
    if row["meta"]["mode"] == "managed":
        from . import goals

        a = task["meta"]["assignment"]["plan"]
        row["meta"].update(
            route_id=a["connection_id"],
            method=a["method"],
            work_id=task["meta"]["work_id"],
            parent_runs=[
                p["meta"]["accepted_run_id"]
                for p in goals.predecessors(tx, task)
                if p["meta"].get("work_id") == task["meta"]["work_id"]
                and not task["meta"].get("release_child")
            ]
            + ([task["meta"]["parent_segment"]] if task["meta"].get("parent_segment") else []),
            ready_since=task["meta"].get("dispatch_ready") or stamp(tx.now),
            budget_mode="simulated",
        )
    budget.reserve(tx, task, details["agent"], row, candidate["estimate"])
    if data["model_override_id"] and not dispatch and not task["meta"].get("override_run_id"):
        task["meta"]["override_run_id"] = row["id"]
    return row


def pause_clock(tx, paused):
    """Exclude wall time spent on system pause from ready-queue aging."""
    occupied = {r["data"]["task_id"] for r in tx.all("runs") if r["data"]["state"] in ACTIVE}
    for task in tx.all("tasks"):
        if task["data"]["state"] != "ready" or task["id"] in occupied:
            continue
        meta = tx.private(task)["meta"]
        if paused:
            if started := meta.get("ready_since"):
                elapsed = max(0, int((tx.now - parse(started)).total_seconds()))
                meta["eligible_wait_seconds"] = meta.get("eligible_wait_seconds", 0) + elapsed
            meta["ready_since"] = None
        else:
            meta["ready_since"] = stamp(tx.now)


def schedule(tx: Tx, project_id=None):
    """Run a bounded admission pass while Kernel holds the capacity lock."""
    from . import effects, goals

    require(tx.actor["role"] == "K", "SCOPE_DENIED")
    if tx.system["data"]["paused"]:
        return []
    effects.resume_waiting(tx, project_id)
    projects = [
        p["id"]
        for p in tx.all("projects")
        if (not project_id or p["id"] == project_id) and tx.scope_active(p["id"])
    ]
    for project in projects:
        goals.refresh(tx, project)
    active = [r for r in tx.all("runs") if r["data"]["state"] in ACTIVE]
    occupied = {r["data"]["task_id"] for r in active}
    counts = Counter(r["meta"]["project_id"] for r in active)
    ranked, admitted = [], []
    observed = not tx.settings.legacy_dispatch
    for task in tx.all("tasks"):
        data = task["data"]
        mandate = tx.find("mandates", data["project_id"]) if tx.settings.m4 else None
        if mandate and mandate["data"]["hold"]:
            continue
        reconsider = (
            data["state"] == "blocked"
            and task["meta"].get("last_rejection")
            and data["blocked_reason"]
            in {"NO_CANDIDATE", "SCOPE_DENIED", "DEADLINE_EXPIRED", "BUDGET_EXCEEDED"}
        )
        if (
            data["project_id"] not in projects
            or task["id"] in occupied
            or not (data["state"] == "ready" or reconsider)
            or data["stale"]
            or not goals.eligible(tx, task)
        ):
            continue
        deadline = _deadline(tx, task)
        ready = parse(task["meta"].get("ready_since") or stamp(tx.now))
        wait = task["meta"].get("eligible_wait_seconds", 0) + max(
            0, int((tx.now - ready).total_seconds())
        )
        metrics = score(data["priority"], wait, tx.now, deadline)
        rank = (-metrics["score600"], task["created_at"], task["id"])
        if assignment := task["meta"].get("assignment"):
            tx.private(task)["meta"]["dispatch_ready"] = stamp(ready)
            a = assignment["plan"]
            if not tx.settings.legacy_dispatch and a["forecast"] == "observed":
                from .optimizer import dispatch_order

                rank = dispatch_order(
                    due_ms=int((deadline - tx.now).total_seconds() * 1000) if deadline else None,
                    priority=data["priority"],
                    wait_ms=wait * 1000,
                    predicted_ms=a["end_ms"] - a["start_ms"],
                    cost=a["estimated_micro"],
                    fallback=rank,
                )
            else:
                observed = False
                rank = (1, 0, 0, 0, 0, *rank)
        else:
            observed = False
            rank = (1, 0, 0, 0, 0, *rank)
        if not tx.settings.legacy_dispatch and wait >= 300:
            rank = (0, -wait, 0, 0, 0, -metrics["score600"], task["created_at"], task["id"])
        ranked.append((rank, task, metrics, deadline))
    # A cold candidate cannot jump ahead of every forecast by sorting
    # "unknown" as zero. Compare all contenders under the same policy.
    if not observed:
        ranked = [((r if r[0] == 0 else (1, 0, 0, 0, 0, *r[-3:])), t, m, d) for r, t, m, d in ranked]
    ranked.sort(key=lambda v: v[0])
    diagnostic = None
    if tx.settings.m4 and ranked and len(active)<tx.settings.global_slots:
        from .dispatch import prioritize
        ranked, diagnostic = prioritize(tx, ranked, active, counts, observed)
    batch = uid()
    for _, task, metrics, deadline in ranked:
        if len(active) >= tx.settings.global_slots:
            break
        project = task["data"]["project_id"]
        if counts[project] >= tx.settings.project_slots:
            continue
        if deadline and deadline <= tx.now:
            options, chosen, details, why, ranks = [], None, None, "DEADLINE_EXPIRED", []
        else:
            options, chosen, details, why, ranks = _candidates(tx, task, metrics, active)
        fingerprint = digest(
            [[c["agent_id"], c["runtime_id"], c["exclusion_reasons"]] for c in options] + [why]
        )
        if chosen is None and task["meta"].get("last_rejection") == fingerprint:
            if why != "CAPACITY_BUSY" and task["data"]["state"] == "ready":
                tx.touch(task)["data"].update(state="blocked", blocked_reason=why)
                task["meta"].update(
                    ready_since=None, eligible_wait_seconds=metrics["eligible_wait_seconds"]
                )
            continue
        if task["data"]["state"] == "blocked" and (chosen or why == "CAPACITY_BUSY"):
            tx.touch(task)["data"].update(state="pending", blocked_reason=None)
            goals.refresh(tx, project)
            require(task["data"]["state"] == "ready", "INVALID_TRANSITION")
        version = tx.get("projects", project)["data"]["graph_revision"]
        decision = tx.add(
            "decisions",
            {
                "task_id": task["id"],
                "graph_revision": version,
                "policy_version": details["snap"]["data"]["policy_version"]
                if details
                else tx.system["meta"].get("policy_version", 1),
                "candidates": deepcopy(options),
                "chosen": deepcopy(chosen),
                "estimate": chosen["estimate"] if chosen else [],
                "reason": why,
                "created_at": stamp(tx.now),
                "price_version": chosen["runtime_id"] if chosen else None,
            },
            {
                "project_id": project,
                "batch_id": batch,
                "ranks": ranks,
                **({"routing": details["routing"]} if details and "routing" in details else {}),
                "deadline": stamp(deadline) if deadline else None,
                "global_free": tx.settings.global_slots - len(active),
                "project_free": tx.settings.project_slots - counts[project],
                "eligible_wait_seconds": metrics["eligible_wait_seconds"],
                "long_wait": metrics["eligible_wait_seconds"] >= 300,
                "dispatch_policy": "observed" if observed else "rules",
                **({"portfolio": diagnostic} if diagnostic else {}),
            },
        )
        if chosen is None:
            task["meta"]["last_rejection"] = fingerprint
            tx.touch(task)["data"]["decision_id"] = decision["id"]
            if why not in ("CAPACITY_BUSY",):
                task["data"].update(state="blocked", blocked_reason=why)
                task["meta"].update(
                    ready_since=None, eligible_wait_seconds=metrics["eligible_wait_seconds"]
                )
            continue
        task["meta"].pop("last_rejection", None)
        run = _admit(tx, task, chosen, details, decision)
        active.append(run)
        admitted.append(run)
        counts[project] += 1
    return admitted
