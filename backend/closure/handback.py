"""Verification is evidence for an owner decision, never the decision itself."""

from copy import deepcopy
from math import ceil

from . import coordination, goals, knowledge, optimizer, presets, study_brief, teamwork
from .core import DomainError, digest, parse, require, stamp
from .crew_tools import compact, table_lines, unpack


def _state(tx, app, status):
    tx.touch(app)["data"]["delivery_state"] = status
    app["meta"]["status"] = status


def checked(tx, task, review, verdict):
    if not task["meta"].get("work_id"):
        return
    app = tx.get("applications", task["meta"]["work_id"])
    m = app["meta"]
    event = review["id"]
    if event in task["meta"]["feedback_events"]:
        return
    tx.private(task)["meta"]["feedback_events"].append(event)
    tx.touch(app)
    if verdict == "pass":
        coordination.publish(tx, app, task)
        for msg in m["inbox"]:
            if msg["run_id"] == task["meta"]["accepted_run_id"]:
                msg["verified_at"] = stamp(tx.now)
        if all(goals.current_proof(tx, tx.get("tasks", tid)) for tid in m["mapping"].values()):
            _state(tx, app, "submitted")
    elif verdict == "fail":
        reason = review["data"]["reason"][:480]
        task["meta"]["feedback"] = (
            "返工 · " + reason + "。逐项核实工具的最新回执和原值，纠正被拒绝的结论。"
        )
        m["history"].append(dict(event=event, why=reason, at=stamp(tx.now), task_id=task["id"]))


def rejected_report(tx, task, run):
    """Only a confirmed, malformed report gets this retry hint. Never replay its text."""
    from .crew_tools import REPORT_RETRY

    ids = run["meta"].get("turn_ids")
    if not ids or run["data"]["error_code"] != "INVALID_INPUT":
        return
    turn = tx.get("turns", ids[-1])
    if (
        turn["meta"]["step"] != "report"
        or turn["data"]["state"] != "completed"
        or turn["data"]["run_id"] != run["id"]
        or run["data"]["result_refs"]
        or run["id"] in task["meta"]["feedback_events"]
    ):
        return
    app = tx.get("applications", task["meta"]["work_id"])
    tx.private(task)["meta"]["feedback_events"].append(run["id"])
    task["meta"]["feedback"] = REPORT_RETRY
    tx.touch(app)["meta"]["history"].append(
        dict(event=run["id"], why=REPORT_RETRY, at=stamp(tx.now), task_id=task["id"])
    )


def _can_return(tx, app, tid):
    task = tx.get("tasks", tid)
    m = app["meta"]
    return (
        not m.get("uncertain")
        and m["status"] == "submitted"
        and parse(m["work"]["until"]) > tx.now
        and task["data"]["execution_rounds"] < task["meta"]["max_attempts"]
        and m["holds"][tid]["calls"] > 0
        and goals.current_proof(tx, task)
    )


def _affected(graph, tid):
    affected = {tid}
    for source in goals.topological(graph["nodes"], goals._edges(graph)):
        if source in affected:
            affected.update(dst for src, dst in goals._edges(graph) if source == src)
    return affected


def _reroute(tx, app, tid, comment):
    """Same graph, same authorities, supersede the minimal downstream closure."""
    from .commission import submit

    m = app["meta"]
    project = tx.get("projects", app["data"]["project_id"])
    graph = tx.get("graphs", project["id"])["data"]
    require(tid in m["mapping"].values() and tid in graph["nodes"] and comment.strip(), "INVALID_INPUT")
    touched = _affected(graph, tid)
    require(touched <= set(m["mapping"].values()), "APPROVAL_STALE", "后继已跨出本批次，请重新送审。")
    require(
        all(_can_return(tx, app, i) for i in touched), "NO_PROGRESS", "超出返工轮数、授权期限或额度。"
    )
    require(
        not any(
            r["meta"]["project_id"] == project["id"] and r["data"]["state"] in ("running", "queued")
            for r in tx.all("runs")
        ),
        "CAPACITY_BUSY",
    )
    old = {i: tx.get("tasks", i) for i in touched}
    mapping = {v: "redo." + k for k, v in m["mapping"].items() if v in touched}

    def node(ident):
        return {"client_ref": mapping[ident]} if ident in touched else {"task_id": ident}

    add = []
    for i in sorted(touched):
        task = old[i]
        teamwork.scope(tx, task, for_execution=False)
        r = task["meta"]["assignment"]
        for cap, actions in teamwork.permissions(r):
            for name in actions:
                require(tx.allowed(r["agent_id"], project["id"], name, cap, i), "SCOPE_DENIED")
        props = teamwork.locked(task)
        props.pop("project_id")
        add.append(
            presets.task(
                mapping[i],
                **props,
                priority=task["data"]["priority"],
                supersedes_id=i,
                max_attempts=task["meta"]["max_attempts"],
            )
        )
    removed = [(a, b) for a, b in goals._edges(graph) if a in touched or b in touched]
    edges = [(node(a), node(b)) for a, b in removed]
    targets = {k: [node(i) for i in sorted(ids)] for k, ids in goals._mappings(graph).items()}
    change = presets.revise(
        project,
        graph["criteria_version"],
        add,
        edges,
        targets,
        reason="成果退回，沿用原授权",
        remove_edges=[{"from": {"task_id": a}, "to": {"task_id": b}} for a, b in removed],
        remove_task_ids=sorted(touched),
    )
    tx.returning_tasks = frozenset(touched)
    try:
        submit(tx, "graph.revise", change, project["version"])
    finally:
        del tx.returning_tasks
    new = {i: tx.id_map[mapping[i]] for i in touched}
    for key, ident in list(m["mapping"].items()):
        if ident not in touched:
            continue
        current = new[ident]
        m["mapping"][key] = current
        m["holds"][current] = m["holds"].pop(ident)
        task = tx.get("tasks", current)
        previous = old[ident]["meta"]
        task["meta"].update(
            work_id=app["id"],
            assignment=deepcopy(previous["assignment"]),
            feedback=comment if ident == tid else "直接依赖已返工，请依据最新交接重新核对。",
            feedback_events=[],
            handoff_ids=[new.get(i, i) for i in previous["handoff_ids"]],
            approved_task=previous["approved_task"],
            **{k:previous[k] for k in ("retrieval_id","retrieval_digest") if k in previous},
        )
        require(digest(teamwork.locked(task)) == previous["approved_task"], "APPROVAL_STALE")
        teamwork.grant(tx, task, m["work"], submit)
    for i in m["mapping"].values():
        if i not in new.values():
            coordination.publish(tx, app, tx.get("tasks", i))
    m["history"].append(dict(replaced=new, at=stamp(tx.now), why=comment))
    _state(tx, app, "executing")


def _billing(tx, app):
    rows = [
        t["data"] | {"rates": t["meta"]}
        for t in tx.all("turns")
        if t["data"].get("application_id") == app["id"] and t["data"]["dispatched"]
    ]
    estimated = 0
    for r in rows:
        if r["input_tokens"] is None or r["output_tokens"] is None:
            estimated = None
            break
        # The price snapshot is pinned to the original call, never today's link.
        estimated += ceil(
            (
                r["input_tokens"] * r["rates"]["input_price"]
                + r["output_tokens"] * r["rates"]["output_price"]
            )
            / 1_000_000
        )
    active = app["meta"]["status"] not in ("accepted", "stopped")
    holds = app["meta"]["holds"].values() if active else []
    return dict(
        calls=len(rows),
        committed_micro=sum(t["ceiling_micro_usd"] for t in rows),
        estimated_micro=estimated,
        held_micro=sum(v["micro"] for v in holds),
        held_calls=sum(v["calls"] for v in holds),
        unknown=bool(app["meta"].get("uncertain")),
    )


def capture(tx, app, runs):
    """Compute anonymous timings from actual leases, including failed attempts."""
    if not runs or any(r["data"]["state"] in ("queued", "running") for r in runs):
        return None
    rejected = {
        r["data"]["request"]["target_run_id"] for r in tx.all("reviews") if r["data"]["status"] == "fail"
    }
    origin = parse(app["data"]["applied_at"])

    def us(ts):
        return max(0, round((parse(ts) - origin).total_seconds() * 1000000))

    messages = [row["data"] for row in tx.all("turns") if row["data"].get("application_id") == app["id"]]
    results = []
    for run in sorted(runs, key=lambda r: r["created_at"]):
        m = run["meta"]
        if not m.get("started_at") or not m.get("ended_at"):
            continue
        calls = [t for t in messages if t["run_id"] == run["id"] and t["dispatched"]]
        tokens = (
            [sum(c[k] for c in calls) for k in ("input_tokens", "output_tokens")]
            if calls
            and all(c["input_tokens"] is not None and c["output_tokens"] is not None for c in calls)
            else [None, None]
        )
        results.append(
            (
                run["id"],
                m.get("parent_runs", []),
                us(m["ready_since"]),
                us(m["started_at"]),
                us(m["ended_at"]),
                run["data"]["state"] not in ("succeeded", "yielded") or run["id"] in rejected,
                *tokens,
            )
        )
    try:
        wire, metrics = optimizer.trace(results)
        return compact(wire), metrics
    except ValueError:
        return None


def present(rendered, name, objective, sections):
    # Only called for current, verified outputs. A language model's prose may
    # mislabel even a correct cell. Keep its raw text separate for inspection.
    method, evidence = rendered["method"], rendered["evidence"]
    figures = table_lines(method, evidence)
    study = study_brief.render(method, evidence, objective)
    if study:
        heading, lines, citations = study
        figures.extend(lines)
        # Different agents may report on the same cited cells. Attribute both,
        # display each row once and keep all per-task evidence and contrasts.
        members, _, rows = sections.setdefault(citations, ([], heading, []))
        if name not in members:
            members.append(name)
        rows.extend(line for line in figures if line not in rows)
    else:
        sections[len(sections)] = ([name], rendered["finding"][:200], figures)
    return figures


def summarize(sections):
    details = []
    for members, heading, rows in sections.values():
        details.append("、".join(members) + " · " + heading)
        details.extend(rows)
    summary = "\n".join(details)
    if len(summary) > 4096:
        # Keep numbers and row labels together, even for many branches.
        summary = summary[:4050].rpartition("\n")[0] + "\n汇总仅列部分内容。请核对下方各任务的全部明细。"
    return summary


def record(tx, app):
    m, d = app["meta"], app["data"]
    graph = tx.get("graphs", d["project_id"])["data"]
    runs = [r for r in tx.all("runs") if r["meta"].get("work_id") == app["id"]]
    tasks = []
    gaps = []
    sections = {}
    stale = False
    for key, tid in m["mapping"].items():
        task = tx.get("tasks", tid)
        tm, td = task["meta"], task["data"]
        role = tm["assignment"]
        current = goals._tree_current(tx, task, {})
        active = tid in graph["nodes"]
        affected = _affected(graph, tid) if active else set()
        can_return = bool(
            affected
            and affected <= set(m["mapping"].values())
            and all(_can_return(tx, app, i) for i in affected)
        )
        run = next((r for r in reversed(runs) if r["data"]["task_id"] == tid), None)
        rm = run["meta"] if run else {}
        data = run["data"] if run else {}
        output = sha = art_id = None
        figures = []
        if data.get("result_refs"):
            proof = data["result_refs"][0]
            art_id = proof["id"]
            sha = tx.get("artifacts", art_id)["data"]["sha256"]
            try:
                output = knowledge.raw_bytes(tx, proof, historical=True).decode()
                if current:
                    rendered = unpack(output)
                    figures = present(rendered, role["plan"]["name"], td["objective"], sections)
            except (DomainError, UnicodeError, ValueError, TypeError, KeyError):
                current = False
        reason = td["blocked_reason"] or data.get("error_code")
        if reason == "AWAIT_CHILD":
            reason = "已释放执行槽，等待子任务独立通过"
        waiting = tm.get("eligible_wait_seconds", 0)
        if tm.get("ready_since"):
            waiting += max(0, int((tx.now - parse(tm["ready_since"])).total_seconds()))
        if waiting >= 300 and td["state"] == "ready":
            reason = "已等待至少五分钟，检查专家、连接与执行槽余量。"
        if td["stale"] or not active or (td["state"] == "succeeded" and not current):
            stale = True
            reason = "材料、交接或核验凭据已失效"
        if not current:
            gaps.append(
                key
                + " · "
                + (
                    reason
                    or {
                        "ready": "等待可用席位",
                        "pending": "等待依赖",
                        "verifying": "等待独立核验或人审",
                        "running": "执行中",
                        "failed": "返工次数耗尽",
                        "cancelled": "已取消",
                    }.get(td["state"], td["state"])
                )
            )
        task_row = dict(
            key=key,
            task_id=tid,
            agent_id=role["agent_id"],
            worker_id=role["worker_id"],
            identity_id=role["identity_id"],
            method=role["plan"]["method"],
            state=td["state"],
            current=current,
            reason=reason,
            can_return=can_return,
            review_id=tm.get("review_id"),
            artifact_id=art_id,
            output=output,
            figures=figures,
            sha256=sha,
            receipt=rm.get("tool_receipt"),
            input_hash=rm.get("binding", {}).get("input_manifest_hash"),
            wait_ms=rm.get("queue_ms", 0) if run else (300000 if waiting >= 300 else 0),
            service_ms=rm.get("service_ms", 0),
            tool_us=rm.get("tool_us", 0),
            rounds=td["execution_rounds"],
            feedback=tm["feedback"],
            args_digest=rm.get("tool_digest"),
            deadline=td["deadline"],
            reader=rm.get("mcp"),
            run_id=run and run["id"],
        )
        tasks.append(task_row)
    state = m["status"]
    if state != "stopped":
        if stale:
            state = "stale"
        elif m.get("uncertain") or any(
            t["state"] in ("failed", "cancelled", "blocked")
            and t["reason"] != "已释放执行槽，等待子任务独立通过"
            for t in tasks
        ):
            state = "blocked"
        elif state in ("submitted", "accepted") and gaps:
            state = "stale"
    if m.get("uncertain"):
        gaps.append("有未决模型调用，保留原占额并停止重派。")
    summary = "" if stale or state == "stopped" else summarize(sections)
    timing = capture(tx, app, runs)
    body = dict(
        application_id=app["id"],
        version=app["version"],
        team_id=d["team_id"],
        graph_revision=graph["revision"],
        state=state,
        tasks=tasks,
        inbox=m["inbox"],
        decisions=m["decisions"],
        gaps=gaps,
        summary=summary,
        trace=timing[0] if timing else None,
        timing=timing[1] if timing else None,
        **_billing(tx, app),
    )
    return dict(**body, digest=digest(body))


def command(tx, name, p, version):
    from .intakes import access

    access(tx)
    app = tx.get("applications", p["application_id"])
    require(app["meta"].get("work") and app["meta"]["owner_id"] == tx.actor["id"], "SCOPE_DENIED")
    tx.check_version(app, version)
    view = record(tx, app)
    require(p["digest"] == view["digest"], "APPROVAL_STALE", "交付内容已更新，请重新核对。")
    action = p["action"]
    require(
        view["state"] not in ("accepted", "stopped")
        and app["meta"]["status"] not in ("accepted", "stopped"),
        "INVALID_TRANSITION",
    )
    if action == "stop":
        require(not p["task_id"])
        _state(tx, app, "stopped")
        for tid in app["meta"]["mapping"].values():
            goals._stop(tx, tx.get("tasks", tid), "OWNER_STOPPED", cancel=True)
    else:
        require(view["state"] == "submitted" and not view["gaps"], "EVIDENCE_MISMATCH")
        for tid in app["meta"]["mapping"].values():
            task = tx.get("tasks", tid)
            teamwork.scope(tx, task, for_execution=False)
            knowledge.guard_snapshot(
                tx,
                tx.get(
                    "snapshots", tx.get("runs", task["meta"]["accepted_run_id"])["data"]["snapshot_id"]
                ),
            )
        if action == "return":
            _reroute(tx, app, p["task_id"], p["comment"])
        else:
            require(action == "accept" and p["task_id"] is None)
            _state(tx, app, "accepted")
            for tid in app["meta"]["mapping"].values():
                task = tx.get("tasks", tid)
                verified = tx.get("runs", task["meta"]["accepted_run_id"])
                snap = tx.get("snapshots", verified["data"]["snapshot_id"])
                tx.private(snap)["meta"]["owner_accepted"] = app["id"]
    if action in ("stop", "accept"):
        # The next sweep may retire only this batch's ephemeral actors.
        # Keep the original expiry, audit trail, outstanding charges and
        # approval-time permission checks intact in this transaction.
        for tid in app["meta"]["mapping"].values():
            role = tx.get("tasks", tid)["meta"]["assignment"]
            agent = tx.get("agents", role["agent_id"])
            tx.private(agent)["meta"]["released_by"] = app["id"]
    app["meta"]["decisions"].append(
        dict(
            action=action,
            task_id=p["task_id"],
            comment=p["comment"],
            at=stamp(tx.now),
            digest=p["digest"],
        )
    )
    goals.refresh(tx, app["data"]["project_id"])
    return app
