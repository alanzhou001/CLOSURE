"""Worker fencing, segment timing, recovery points, and loss handling.

All state mutations here run inside a Kernel transaction. A claim consumes
one Run for life. Polling, token exchange and heartbeat never reset the
execution round, decision, reservation, or the absolute segment deadline.
"""

from copy import deepcopy
from datetime import timedelta

from . import budget, decision
from .core import DomainError, Tx, parse, ref, require, stamp


def _worker(tx):
    require(tx.actor["role"] == "W", "SCOPE_DENIED")
    worker = tx.get("workers", tx.actor.get("worker_id", tx.actor["id"]))
    require(
        worker["data"]["enabled"]
        and parse(worker["data"]["expires_at"]) > tx.now
        and tx.actor.get("credential_epoch", 0) == worker["meta"].get("credential_epoch", 0),
        "INVALID_CREDENTIAL",
    )
    return worker


def _ttl(tx, run):
    data, meta = run["data"], run["meta"]
    worker = tx.get("workers", data["worker_id"])
    deadlines = [parse(worker["data"]["expires_at"]), parse(meta["deadline_at"])]
    agent = tx.get("agents", meta["principal_agent_id"])
    for row in budget._agents(tx, agent):
        if row["data"]["expires_at"]:
            deadlines.append(parse(row["data"]["expires_at"]))
    return min(deadlines)


def _guard_time(tx, end):
    require(tx.now < end, "LEASE_LOST")
    tx.guard(lambda: require(tx.now < end, "LEASE_LOST"))


def _check_worker(tx, run, worker):
    d, m = run["data"], run["meta"]
    trust = "gateway" if d["segment_kind"] == "dispatch" else "business"
    require(
        d["worker_id"] == worker["id"]
        and decision.live_worker(worker, tx.now, m["project_id"], d["runtime_id"], trust)
        and m["credential_epoch"] == worker["meta"].get("credential_epoch", 0),
        "LEASE_LOST",
    )


def validate(tx, run):
    data, meta = run["data"], run["meta"]
    require(not tx.system["data"]["paused"], "PAUSED")
    require(
        data["state"] == "running"
        and not data["stop_requested"]
        and meta["execution_epoch"] == tx.system["data"]["execution_epoch"],
        "LEASE_LOST",
    )
    worker = tx.get("workers", data["worker_id"])
    _check_worker(tx, run, worker)
    claimrow = tx.get("_claims", meta["claim_id"])
    claimed = claimrow["data"]
    require(
        claimed["revoked_at"] is None
        and claimed["run_id"] == run["id"]
        and claimed["worker_id"] == worker["id"]
        and claimed["fence"] == data["fence"]
        and claimed["instance_epoch"] == tx.system["meta"]["instance_epoch"]
        and claimed["execution_epoch"] == meta["execution_epoch"],
        "LEASE_LOST",
    )
    if tx.actor["role"] == "R":
        actor = tx.actor
        require(
            actor["id"] == (data["agent_id"] or data["worker_id"])
            and actor["run_id"] == run["id"]
            and actor["worker_id"] == data["worker_id"]
            and actor["claim_id"] == claimrow["id"]
            and actor["fence"] == data["fence"]
            and actor["token_epoch"] == meta["token_epoch"]
            and actor["execution_epoch"] == meta["execution_epoch"]
            and actor["instance_epoch"] == claimed["instance_epoch"],
            "LEASE_LOST",
        )
    elif tx.actor["role"] == "W":
        require(_worker(tx)["id"] == worker["id"], "SCOPE_DENIED")
    else:
        require(tx.actor["role"] == "K", "SCOPE_DENIED")
    _guard_time(tx, min(parse(data["lease_until"]), _ttl(tx, run)))
    task = tx.get("tasks", data["task_id"])
    require(task["data"]["state"] == "running", "LEASE_LOST")
    decision.validate_binding(tx, run)


def point(tx, source_run, target_task, reason="delegate", intent_id=None):
    """A point binds the destination, lineage, and next ordinal; admission is provisional."""
    for existing in tx.all("_points"):
        prev = existing["data"]
        if (prev["source_run_id"], prev["reason"]) == (source_run["id"], reason):
            require(
                prev["task_id"] == target_task["id"] and prev["intent_id"] == intent_id,
                "INVALID_TRANSITION",
            )
            return existing["id"]
    data = source_run["data"]
    round_row = tx.get("_rounds", data["execution_round_id"])["data"]
    require(target_task["meta"]["work_unit_id"] == round_row["work_unit_id"], "INVALID_TRANSITION")
    prior_id = target_task["meta"].get("recovery_point_id")
    if prior_id:
        require(tx.get("_points", prior_id)["data"]["state"] != "available", "INVALID_TRANSITION")
    previous = tx.find("_points", data["recovery_point_id"]) if data["recovery_point_id"] else None
    refs = deepcopy(previous["data"]["checkpoint_refs"] if previous else [])
    refs.extend(
        ref(row)
        for row in tx.all("artifacts")
        if row["data"]["run_id"] == source_run["id"]
        and row["data"]["available"]
        and not row["data"]["stale"]
    )
    require(len(refs) <= 200, "INVALID_INPUT", "Too many checkpoint references")
    kind = "dispatch" if reason in {"dispatch", "reapproval", "before_send"} else "resume"
    saved = tx.add(
        "_points",
        {
            "task_id": target_task["id"],
            "source_run_id": source_run["id"],
            "intent_id": intent_id,
            "execution_round_id": data["execution_round_id"],
            "reason": reason,
            "kind": kind,
            "state": "available",
            "resume_seq": round_row["segment_count"],
            "resumed_run_id": None,
            "consumed_at": None,
            "checkpoint_refs": refs,
        },
    )
    target_task["meta"]["recovery_point_id"] = saved["id"]
    tx.private(target_task)
    return saved["id"]


def check_point(tx, task, row, limits):
    p = row["data"]
    rd = tx.get("_rounds", p["execution_round_id"])["data"]
    require(
        p["state"] == "available"
        and task["meta"]["recovery_point_id"] == row["id"]
        and p["task_id"] == task["id"]
        and p["resume_seq"] == rd["segment_count"]
        and rd["work_unit_id"] == task["meta"]["work_unit_id"],
        "INVALID_TRANSITION",
    )
    need = 2 if p["kind"] == "dispatch" else 1
    require(
        rd["segment_count"] - 1 + need <= min(limits["max_resume_segments"], rd["max_resume_segments"]),
        "NO_PROGRESS",
        "Continuation limit reached",
    )
    remaining = min(limits["max_auto_seconds"], rd["max_auto_seconds"]) * 1000 - rd["elapsed_ms"]
    require(remaining >= need * 1000, "NO_PROGRESS", "Insufficient remaining execution time")
    if p["intent_id"]:
        from . import effects

        effect = tx.get("effects", p["intent_id"])
        if p["kind"] == "dispatch":
            effects.eligible(tx, effect)
        else:
            require(effect["data"]["status"]["state"] == "confirmed", "EFFECT_UNKNOWN")
    else:
        require(
            any(
                d["data"]["resume_task_id"] == task["id"] and d["data"]["state"] == "released"
                for d in tx.all("delegations")
            ),
            "INVALID_TRANSITION",
        )


def check_continuation(tx, run, needed):
    """Before a proposal, escrow both a dispatch and its business continuation."""
    rd = tx.get("_rounds", run["data"]["execution_round_id"])["data"]
    running = run["data"]["state"] == "running"
    now_ms = (
        max(0, int((tx.now - parse(run["meta"]["started_at"])).total_seconds() * 1000)) if running else 0
    )
    require(
        rd["segment_count"] - 1 + needed <= rd["max_resume_segments"]
        and rd["elapsed_ms"] + now_ms + 1000 * needed <= 1000 * rd["max_auto_seconds"],
        "NO_PROGRESS",
    )


def _round(tx, run, task):
    data, meta = run["data"], run["meta"]
    limits = meta["limits"]
    if data["segment_kind"] == "work":
        require(not task["meta"].get("recovery_point_id"), "INVALID_TRANSITION")
        prior = sum(r["data"]["work_unit_id"] == task["meta"]["work_unit_id"] for r in tx.all("_rounds"))
        rounds = max(prior, task["data"]["execution_rounds"])
        require(rounds < min(limits["max_attempts"], task["meta"]["max_attempts"]), "NO_PROGRESS")
        row = tx.add(
            "_rounds",
            {
                "work_unit_id": task["meta"]["work_unit_id"],
                "round_no": rounds + 1,
                "started_at": stamp(tx.now),
                "elapsed_ms": 0,
                "segment_count": 1,
                "max_resume_segments": min(8, limits["max_resume_segments"]),
                "max_auto_seconds": limits["max_auto_seconds"],
            },
        )
        data["execution_round_id"] = row["id"]
        task["data"]["execution_rounds"] = rounds + 1
    else:
        saved = tx.get("_points", data["recovery_point_id"])
        check_point(tx, task, saved, limits)
        require(saved["data"]["kind"] == data["segment_kind"], "INVALID_TRANSITION")
        row = tx.get("_rounds", data["execution_round_id"])
        rd = tx.touch(row)["data"]
        rd["segment_count"] += 1
        rd["max_resume_segments"] = min(limits["max_resume_segments"], rd["max_resume_segments"])
        rd["max_auto_seconds"] = min(limits["max_auto_seconds"], rd["max_auto_seconds"])
        tx.touch(saved)["data"].update(
            state="consumed", consumed_at=stamp(tx.now), resumed_run_id=run["id"]
        )
        task["meta"]["recovery_point_id"] = None
    rd = row["data"]
    remaining = rd["max_auto_seconds"] * 1000 - rd["elapsed_ms"]
    if data["segment_kind"] == "dispatch":
        remaining -= 1000
    ms = min(remaining, limits["timeout_seconds"] * 1000, 365 * 86400000)
    require(ms > 0, "NO_PROGRESS")
    meta.update(started_at=stamp(tx.now), deadline_at=stamp(tx.now + timedelta(milliseconds=ms)))


def claim(tx: Tx, p):
    require(not tx.system["data"]["paused"], "PAUSED")
    worker = _worker(tx)
    offered = set(p["runtime_ids"]) & set(worker["data"]["runtime_ids"])
    require(offered, "SCOPE_DENIED")
    for run in sorted(tx.all("runs"), key=lambda r: (r["created_at"], r["id"])):
        data, meta = run["data"], run["meta"]
        if data["state"] != "queued" or data["runtime_id"] not in offered:
            continue
        if "task_ids" in worker["meta"] and data["task_id"] not in worker["meta"]["task_ids"]:
            continue
        trust = "gateway" if data["segment_kind"] == "dispatch" else "business"
        if not decision.live_worker(worker, tx.now, meta["project_id"], data["runtime_id"], trust):
            continue
        task = tx.get("tasks", data["task_id"])
        if meta.get("mode") == "managed" and worker["id"] != task["meta"]["assignment"]["worker_id"]:
            continue
        try:
            _queued_ok(tx, run, task)
        except DomainError as err:
            stop(tx, run, err.code)
            continue
        _round(tx, run, task)
        data.update(worker_id=worker["id"], state="running", fence=data["fence"] + 1)
        meta.update(
            execution_epoch=tx.system["data"]["execution_epoch"],
            credential_epoch=worker["meta"].get("credential_epoch", 0),
        )
        end = min(tx.now + timedelta(seconds=tx.settings.lease_seconds), _ttl(tx, run))
        _guard_time(tx, end)
        data["lease_until"] = stamp(end)
        receipt = tx.add(
            "_claims",
            {
                "run_id": run["id"],
                "worker_id": worker["id"],
                "fence": data["fence"],
                "token_epoch": 0,
                "instance_epoch": tx.system["meta"]["instance_epoch"],
                "execution_epoch": meta["execution_epoch"],
                "lease_until": data["lease_until"],
                "revoked_at": None,
            },
        )
        meta["claim_id"] = receipt["id"]
        tx.touch(run)
        tx.touch(task)["data"].update(state="running", blocked_reason=None)
        if data["agent_id"]:
            tx.touch(tx.get("agents", data["agent_id"]))["data"]["busy"] = True
        tx.touch(worker)["data"]["last_seen"] = stamp(tx.now)
        return {
            "lease": {
                "claim_id": receipt["id"],
                "run_id": run["id"],
                "fence": data["fence"],
                "lease_until": data["lease_until"],
            }
        }
    return {"lease": None}


def exchange(tx, p):
    worker = _worker(tx)
    receipt = tx.get("_claims", p["claim_id"])
    require(receipt["data"]["worker_id"] == worker["id"], "SCOPE_DENIED")
    run = tx.get("runs", receipt["data"]["run_id"])
    validate(tx, run)
    d, m = run["data"], run["meta"]
    m["token_epoch"] += 1
    tx.private(run)
    tx.touch(receipt)["data"]["token_epoch"] = m["token_epoch"]
    end = min(
        parse(d["lease_until"]), tx.now + timedelta(seconds=tx.settings.token_seconds), _ttl(tx, run)
    )
    token = tx.issue(
        "R",
        d["agent_id"] or worker["id"],
        end,
        worker_id=worker["id"],
        run_id=run["id"],
        claim_id=receipt["id"],
        execution_epoch=m["execution_epoch"],
        credential_epoch=m["credential_epoch"],
        token_epoch=m["token_epoch"],
        fence=d["fence"],
    )
    return {
        "run_token": token,
        "expires_at": stamp(end),
        "allowed_actions": tx.actions(run),
        "project_id": m["project_id"],
        "run_id": run["id"],
        "fence": d["fence"],
    }


def lease(tx, run):
    require(tx.actor["role"] == "R", "SCOPE_DENIED")
    validate(tx, run)
    d, m = run["data"], run["meta"]
    task = tx.get("tasks", d["task_id"])
    td = task["data"]
    project = tx.get("projects", td["project_id"])
    dispatch = d["segment_kind"] == "dispatch"
    tools = [b["tool_id"] for b in m["binding"]["tool_bindings"]]
    graph = None
    if not dispatch and "graph.revise" in tx.actions(run):
        graph = tx.get("graphs", project["id"])["data"]
    return deepcopy(
        {
            **{
                k: d[k]
                for k in (
                    "worker_id",
                    "agent_id",
                    "spec_id",
                    "task_id",
                    "runtime_id",
                    "model_id",
                    "snapshot_id",
                    "segment_kind",
                    "dispatch_intent_id",
                    "recovery_point_id",
                    "fence",
                    "lease_until",
                    "execution_round_id",
                )
            },
            "run_id": run["id"],
            "task_version": task["version"],
            "project_version": project["version"],
            "project_id": project["id"],
            "criteria_version": td["criteria_version"],
            "graph": graph,
            **{k: m[k] for k in ("graph_revision", "policy_version", "binding", "actions", "limits")},
            "objective": "执行已批准动作" if dispatch else td["objective"],
            "criteria": ["记录可信回执"] if dispatch else td["criteria"],
            "tool_ids": tools,
            "required_inputs": [] if dispatch else td["required_inputs"],
            "required_tool_ids": tools if dispatch else td["required_tool_ids"],
        }
    )


def match(tx, run, p):
    require(tx.actor["role"] == "R", "SCOPE_DENIED")
    require(run["id"] == p["run_id"] and run["data"]["fence"] == p["fence"], "LEASE_LOST")
    validate(tx, run)


def heartbeat(tx, run, p):
    match(tx, run, p)
    end = min(tx.now + timedelta(seconds=tx.settings.lease_seconds), _ttl(tx, run))
    deadline = stamp(end)
    tx.touch(run)["data"]["lease_until"] = deadline
    tx.touch(tx.get("_claims", run["meta"]["claim_id"]))["data"]["lease_until"] = deadline
    return {"lease_until": deadline, "stop": False, "reason": None}


def terminal(tx, run, state, reason=None):
    d, m = run["data"], run["meta"]
    require(d["state"] in decision.ACTIVE, "LEASE_LOST")
    if d["state"] == "running":
        claimrow = tx.get("_claims", m["claim_id"])
        tx.touch(claimrow)["data"]["revoked_at"] = stamp(tx.now)
        end = min(tx.now, parse(d["lease_until"]), parse(m["deadline_at"]))
        start = parse(m["started_at"])
        rd = tx.get("_rounds", d["execution_round_id"])
        tx.touch(rd)["data"]["elapsed_ms"] += max(0, int((end - start).total_seconds() * 1000))
        if d["agent_id"]:
            agent = tx.get("agents", d["agent_id"])
            busy = any(
                r["data"]["agent_id"] == agent["id"]
                and r["id"] != run["id"]
                and r["data"]["state"] == "running"
                for r in tx.all("runs")
            )
            if busy != agent["data"]["busy"]:
                tx.touch(agent)["data"]["busy"] = busy
    else:
        require(state == "cancelled", "INVALID_TRANSITION")
    d.update(state=state, usage=budget.close(tx, run), lease_until=None)
    m.update(ended_at=stamp(tx.now), end_reason=reason)
    tx.touch(run)


def yield_run(tx, run, reason):
    if reason in ("delegate", "delegated", "task.delegate"):
        check_continuation(tx, run, 1)
    terminal(tx, run, "yielded", reason)


def _has_unknown(tx, run):
    if run["meta"].get("mode") == "managed":
        app = tx.get("applications", run["meta"]["work_id"])
        if app["meta"].get("uncertain") or any(
            tx.get("turns", tid)["data"]["state"] in ("running", "unknown", "cancelled")
            for tid in run["meta"].get("turn_ids", [])
        ):
            return True
    return any(r["data"]["state"] == "unknown" for r in budget.reservations(tx, run["id"]))


def _block(tx, task, reason):
    if task["data"]["state"] in ("pending", "ready", "running", "verifying"):
        tx.touch(task)["data"].update(state="blocked", blocked_reason=reason)


def stop(tx, run, reason):
    from . import effects

    if run["data"]["state"] not in decision.ACTIVE:
        return
    d = run["data"]
    d["stop_requested"] = True
    task = tx.get("tasks", d["task_id"])
    if d["segment_kind"] == "dispatch" and effects.interrupt(tx, run):
        return
    terminal(tx, run, "cancelled", reason)
    if reason == "WORKER_REVOKED" and d["segment_kind"] == "dispatch":
        _block(tx, task, "DISPATCH_INTERRUPTED")
        effects.recover_before_send(tx, task, run)
        return
    _block(tx, task, reason)


def invalidate(tx, run):
    if run["data"]["state"] == "queued":
        stop(tx, run, "SNAPSHOT_STALE")
    elif run["data"]["state"] == "running":
        tx.touch(run)["data"]["stop_requested"] = True


def _check_live_output(tx, run, outputs):
    """A business Worker may deliver only the artifact attested by this Run's metered API call."""
    d, m = run["data"], run["meta"]
    require(
        len(outputs) == 1 and outputs[0]["kind"] == "artifact" and m.get("provider_call_id"),
        "EVIDENCE_MISMATCH",
    )
    artifact = tx.get("artifacts", outputs[0]["id"])["data"]
    call = tx.get("_m2_calls", m["provider_call_id"])
    billing, proof = call["data"], call["meta"]
    charge = tx.get("_charges", proof["charge"])["data"]
    model = tx.get("capabilities", d["model_id"])
    require(
        billing["state"] == "confirmed"
        and billing["operation"] == "call"
        and model["meta"]["config_ref"] == "api." + billing["provider"]
        and proof["run"] == charge["run_id"] == run["id"]
        and proof["fence"] == d["fence"]
        and proof["model_id"] == d["model_id"]
        and proof["model_revision"] == m["revisions"][d["model_id"]]
        and proof["snapshot_id"] == d["snapshot_id"]
        and proof["input_manifest_hash"] == m["binding"]["input_manifest_hash"]
        and charge["state"] == "settled"
        and charge["unit"] == "calls"
        and charge["actual"] == 1
        and artifact["mime"] == "application/json"
        and artifact["sha256"] == proof.get("output_sha256"),
        "EVIDENCE_MISMATCH",
    )


def finish(tx, run, p):
    from . import knowledge, verification

    match(tx, run, p)
    data = run["data"]
    require(data["segment_kind"] != "dispatch", "SCOPE_DENIED")
    task = tx.get("tasks", data["task_id"])
    result = p["result"]
    state = result["status"]
    require(state in ("succeeded", "failed", "unknown", "cancelled"), "INVALID_TRANSITION")
    outputs = result["output_refs"]
    require(state != "succeeded" or outputs, "EVIDENCE_MISMATCH")
    for output in outputs:
        if output["kind"] == "artifact":
            row = tx.get("artifacts", output["id"])
            require(
                row["data"]["run_id"] == run["id"] and row["data"]["project_id"] == tx.project(task),
                "EVIDENCE_MISMATCH",
            )
        else:
            row = tx.get("knowledge_versions", output["id"])
            require(
                row["data"]["author_run_id"] == run["id"]
                and row["data"]["status"] in ("proposed", "accepted"),
                "EVIDENCE_MISMATCH",
            )
        knowledge.raw_bytes(tx, output)
    if state == "succeeded" and run["meta"].get("mode") == "managed":
        from .teamwork import attest

        attest(tx, run, outputs)
    if state == "succeeded" and run["meta"].get("mode") == "live":
        _check_live_output(tx, run, outputs)
    data.update(result_refs=outputs, error_code=result["error_code"])
    terminal(tx, run, state, result["error_code"])
    if result["usage"] and result["usage"] != data["usage"]:
        run["meta"]["reported_usage"] = result["usage"]
        run["meta"]["usage_discrepancy"] = True
    if state == "succeeded":
        verification.finish(tx, run)
    elif state == "failed" and not _has_unknown(tx, run):
        can_retry = task["data"]["execution_rounds"] < min(
            task["meta"]["max_attempts"], run["meta"]["limits"]["max_attempts"]
        )
        if can_retry and run["meta"].get("mode") == "managed":
            from .handback import rejected_report

            rejected_report(tx, task, run)
        tx.touch(task)["data"].update(state="ready" if can_retry else "failed", blocked_reason=None)
        task["meta"]["ready_since"] = stamp(tx.now) if can_retry else None
    else:
        _block(tx, task, "RUN_" + state.upper())
    return run


def _queued_ok(tx, run, task):
    from . import goals

    require(task["data"]["state"] == "ready" and goals.eligible(tx, task), "INVALID_TRANSITION")
    deadline = decision._deadline(tx, task)
    require(not deadline or deadline > tx.now, "INVALID_TRANSITION")
    if deadline:
        tx.guard(lambda: require(deadline > tx.now, "INVALID_TRANSITION"))
    decision.validate_binding(tx, run)
    budget.validate_reservations(tx, run)
    if run["data"]["recovery_point_id"]:
        check_point(tx, task, tx.get("_points", run["data"]["recovery_point_id"]), run["meta"]["limits"])


def _can_recompute(tx, task, run):
    if run["meta"].get("mode") == "managed" and run["meta"].get("turn_ids"):
        return False
    if _has_unknown(tx, run) or not tx.scope_active(run["meta"]["project_id"]):
        return False
    if any(
        e["meta"]["lineage_id"] == task["meta"]["lineage_id"]
        and e["data"]["status"]["state"] in {"dispatching", "unknown", "waiting_approval", "approved"}
        for e in tx.all("effects")
    ):
        return False
    try:
        decision.validate_binding(tx, run)
    except DomainError:
        return False
    return True


def _expire_agents(tx):
    """Child-first draining never discards outstanding charges, cases, or historical grants."""
    count = 0
    agents = sorted(tx.all("agents"), key=lambda a: -a["data"]["depth"])
    for agent in agents:
        data = agent["data"]
        released = agent["meta"].get("released_by")
        if (
            data["state"] == "archived"
            or not data["expires_at"]
            or (not released and parse(data["expires_at"]) > tx.now)
        ):
            continue
        if any(
            r["data"]["state"] in decision.ACTIVE and r["meta"]["principal_agent_id"] == agent["id"]
            for r in tx.all("runs")
        ) or any(
            a["data"]["parent_id"] == agent["id"] and a["data"]["state"] != "archived" for a in agents
        ):
            if data["state"] == "ready":
                tx.touch(agent)["data"]["state"] = "paused"
                count += 1
            continue
        tx.touch(agent)["data"]["state"] = "archived"
        budget.release(tx, agent)
        if released:
            from . import teamwork

            teamwork.retire(tx, tx.get("applications", released))
            tx.event("agent.changed", agent)
        else:
            tx.event("agent.changed", agent, "TTL_EXPIRED")
        count += 1
    return count


def sweep(tx):
    """Idempotently retire invalid work. Never invoke a tool from a recovery scan."""
    from . import effects

    require(tx.actor["role"] == "K", "SCOPE_DENIED")
    count = effects.expire(tx)
    for run in tx.all("runs"):
        d, m = run["data"], run["meta"]
        if d["state"] not in decision.ACTIVE:
            continue
        task = tx.get("tasks", d["task_id"])
        if d["state"] == "queued":
            if not tx.system["data"]["paused"]:
                try:
                    _queued_ok(tx, run, task)
                except DomainError as err:
                    stop(tx, run, err.code)
                    count += 1
            else:
                agent = tx.get("agents", m["principal_agent_id"])
                if agent["data"]["expires_at"] and parse(agent["data"]["expires_at"]) <= tx.now:
                    stop(tx, run, "TTL_EXPIRED")
                    count += 1
            continue
        lost = parse(d["lease_until"]) <= tx.now
        revoked = d["stop_requested"] or m["execution_epoch"] != tx.system["data"]["execution_epoch"]
        try:
            validate(tx, run)
            continue
        except DomainError:
            pass
        count += 1
        if d["segment_kind"] == "dispatch" and effects.interrupt(tx, run):
            continue
        terminal(tx, run, "unknown" if lost else "cancelled", "LEASE_LOST" if lost else "REVOKED")
        if task["data"]["state"] != "running":
            continue
        if d["segment_kind"] == "dispatch":
            _block(tx, task, "DISPATCH_INTERRUPTED")
            effects.recover_before_send(tx, task, run)
        elif lost and not revoked and not tx.system["data"]["paused"] and _can_recompute(tx, task, run):
            can_retry = task["data"]["execution_rounds"] < min(
                task["meta"]["max_attempts"], m["limits"]["max_attempts"]
            )
            tx.touch(task)["data"].update(state="ready" if can_retry else "failed", blocked_reason=None)
            task["meta"]["ready_since"] = stamp(tx.now) if can_retry else None
        else:
            _block(tx, task, "EXECUTION_STOPPED")
    effects.resume_waiting(tx)
    return count + _expire_agents(tx)
