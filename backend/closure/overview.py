"""An owner-only projection over one committed snapshot and one event watermark."""

from collections import defaultdict

from . import decision, dispatch, facets, goals, intakes
from .core import parse, stamp


def _charges(tx):
    for turn in tx.all("turns"):
        d, m = turn["data"], turn["meta"]
        if not d["dispatched"]:
            continue
        pid = identity = None
        if run_id := d.get("run_id"):
            t = tx.get("tasks", tx.get("runs", run_id)["data"]["task_id"])
            pid = tx.project(t)
            identity = t["meta"]["assignment"]["identity_id"]
        elif d.get("intake_id"):
            request = tx.get("intakes", d["intake_id"])["data"]
            pid = request["project_id"] or request.get("target_id")
            identity = request["identity_id"]
        elif d.get("conversation_id"):
            identity = tx.get("conversations", d["conversation_id"])["data"]["identity_id"]
        elif d.get("signal_id"):
            identity = m["identity_id"]
        estimate = None
        # Keep unknown distinct from known zero. Do not reprice old turns
        # using today's table or infer a share of a global coordination call.
        if (
            d["input_tokens"] is not None
            and d["output_tokens"] is not None
            and "input_price" in m
            and "output_price" in m
        ):
            estimate = (
                d["input_tokens"] * m["input_price"] + d["output_tokens"] * m["output_price"] + 999999
            ) // 1000000
        yield dict(
            project_id=pid,
            turn_id=turn["id"],
            at=d["started_at"],
            identity_id=identity,
            state=d["state"],
            purpose=d["purpose"],
            estimated=estimate,
            input_tokens=d["input_tokens"],
            output_tokens=d["output_tokens"],
            micro=d["actual_micro_usd"],
            reserved=d["ceiling_micro_usd"],
        )


def _holds(tx):
    for app in tx.all("applications"):
        m = app["meta"]
        if "holds" in m and m["status"] not in ("accepted", "stopped"):
            yield dict(
                application_id=app["id"],
                project_id=tx.project(app),
                **{k: sum(v[k] for v in m["holds"].values()) for k in ("calls", "micro")},
            )


def _todos(tx):
    def add(row, title, pid=None):
        return dict(
            kind=row["kind"],
            id=row["id"],
            version=row["version"],
            project_id=pid or tx.project(row),
            title=title,
            at=row["created_at"],
        )

    for r in tx.all("proposals"):
        if r["data"]["state"] == "pending":
            yield add(r, "审核方案", r["data"].get("target_id"))
    for r in tx.all("intakes"):
        if r["data"]["state"] == "clarifying":
            yield add(r, "补充需求", r["data"].get("target_id"))
    for r in tx.all("approvals"):
        if r["data"]["status"] == "pending":
            yield add(r, "批准或拒绝动作")
    for r in tx.all("effects"):
        if r["data"]["status"]["state"] == "unknown" and not r["data"].get("case_id"):
            yield add(r, "核对动作结果")
    for r in tx.all("reviews"):
        if r["data"]["status"] == "pending" and r["data"]["reviewer_kind"] == "human":
            yield add(r, "独立评审", tx.project(tx.get("tasks", r["data"]["request"]["task_id"])))
    for r in tx.all("reconciliations"):
        if r["data"]["unresolved"]:
            yield add(r, "未决账目")
    for r in tx.all("applications"):
        why = {"submitted": "验收成果", "stale": "检查失效证据", "blocked": "检查工作阻塞"}.get(
            r["data"].get("delivery_state")
        )
        if why:
            yield add(r, why)
    for r in tx.all("turns"):
        if r["data"]["state"] == "unknown":
            app = r["data"].get("application_id")
            yield add(r, "核对模型回执", tx.project(tx.get("applications", app)) if app else None)
    for r in tx.all("recipes"):
        if r["data"]["state"] == "pending":
            yield add(r, "隔离检查技能")
    claimed = set()
    for r in tx.all("signals"):
        d = r["data"]
        if d["state"] == "open":
            claimed.update(d["task_ids"])
            yield add(
                r,
                {
                    "conflict": "共享资源冲突",
                    "deadline": "截止时间临近",
                    "duplicate": "核对重复工作",
                    "blocked": "检查阻塞",
                    "verification": "协调核验顺序",
                }[d["family"]],
            )
    for t in tx.all("tasks"):
        d = t["data"]
        if t["id"] not in claimed and d["state"] == "blocked" and not d["stale"]:
            yield add(t, "复核执行权限" if d["blocked_reason"] == "SCOPE_DENIED" else "检查阻塞")
    for r in tx.all("mandates"):
        if r["data"]["hold"] and not any(
            tx.project(tx.get("tasks", i)) == tx.project(r) for i in claimed
        ):
            yield add(r, "确认放行")


def _calendar(tx, tasks):
    managed = [t for t in tasks if t["meta"].get("assignment")]
    limits = dispatch.limits(tx.settings, {tx.project(t) for t in tasks}, managed)
    users = defaultdict(list)
    for run in tx.all("runs"):
        if run["data"]["state"] in decision.ACTIVE:
            t = tx.get("tasks", run["data"]["task_id"])
            keys = (
                dispatch.resources(t)
                if t["meta"].get("assignment")
                else ("global", "project/" + tx.project(t))
            )
            for key in keys:
                users[key].append(t["id"])
    return limits, users


def _queue(tx):
    tasks = [tx.get("tasks", i) for g in tx.all("graphs") for i in g["data"]["nodes"]]
    limits, users = _calendar(tx, tasks)
    # Verification happens atomically inside the next service cycle. Show
    # prospective ordering separately from a running worker or a human review.
    verification = [
        j["data"]["request"]["task_id"]
        for j in dispatch.review_order(tx, tx.all("_verification_jobs"))
        if j["data"]["state"] in ("waiting", "assigned")
        and tx.get("tasks", j["data"]["request"]["task_id"])["meta"].get("work_id")
        and tx.scope_active(j["data"]["project_id"])
    ]
    slots = limits["review"]
    messages, delegates, children = defaultdict(list), defaultdict(list), defaultdict(list)
    for r in tx.all("messages"):
        if tid := r["meta"].get("task_id"):
            messages[tid].append(r["id"])
    for r in tx.all("delegations"):
        d = r["data"]
        for t in {d["parent_task_id"], d["child_task_id"], d["resume_task_id"]}:
            delegates[t].append(r["id"])
        if d["state"] in ("waiting", "blocked"):
            children[d["resume_task_id"]].append(d["child_task_id"])
    rows = {}
    order = []
    for task in tasks:
        d, m, i = task["data"], task["meta"], task["id"]
        pid = tx.project(task)
        state = d["state"] if not d["stale"] else "stale"
        a = m.get("assignment", {})
        plan = a.get("plan", {})
        agent = d["assigned_agent_id"]
        seat = tx.find("participations", agent) if agent else None
        identity = a.get("identity_id") or (seat and seat["data"]["identity_id"])
        wait = int(m.get("eligible_wait_seconds", 0))
        if m.get("ready_since") and state == "ready":
            wait += max(0, int((tx.now - parse(m["ready_since"])).total_seconds()))
        due = decision._deadline(tx, task)
        mandate = tx.find("mandates", pid)
        deps = goals.predecessors(tx, task)
        blocking = set(children[i])
        reasons = []
        if plan:
            reasons.append(plan["reason"])
        if state not in (*goals.TERMINAL, "stale"):
            if d["blocked_reason"]:
                reasons.append(d["blocked_reason"])
            if not m.get("release_child"):
                for parent in deps:
                    if parent["data"]["state"] != "succeeded" or parent["data"]["stale"]:
                        blocking.add(parent["id"])
            if wait >= 300:
                reasons.append("等待已超 5 分钟，优先复查")
            if not tx.scope_active(pid):
                reasons.append("项目范围暂停")
            if mandate and mandate["data"]["hold"]:
                reasons.append("等待你确认放行")
            if dispatch.priority(tx, pid, i):
                reasons.append("你已批准优先时序")
            if m.get("wait_for_delegation"):
                blocking.add(m["wait_for_delegation"])
                reasons.append("等待父任务选择")
            if state == "ready":
                if plan and plan["forecast"] != "observed":
                    reasons.append("观察不足，沿用规则")
                if not m.get("wait_for_delegation"):
                    points = decision.score(d["priority"], wait, tx.now, due)
                    order.append(
                        (
                            not dispatch.priority(tx, pid, i),
                            wait < 300,
                            -points["score600"],
                            task["created_at"],
                            i,
                        )
                    )
                    for key in dispatch.resources(task) if a else ("global", "project/" + pid):
                        if len(users[key]) >= limits.get(key, 1):
                            blocking.update(users[key])
                            reasons.append(
                                {
                                    "identity": "专家占用",
                                    "connection": "模型连接占用",
                                    "global": "执行槽已满",
                                    "project": "项目满载",
                                    "tool": "工具占用",
                                    "context": "上下文额度占用",
                                }[key.split("/")[0]]
                            )
            if state == "verifying":
                reasons.append("等待独立核验")
                if i in verification:
                    if not slots:
                        reasons.append("核验席位暂不可用")
                    elif verification.index(i) >= slots:
                        blocking.update(verification[: verification.index(i)])
                        reasons.append("等待前序核验")
                    else:
                        reasons.append("下一轮可核验")
        rows[i] = dict(
            task_id=i,
            project_id=pid,
            identity_id=identity,
            agent_id=agent,
            state=state,
            waiting_seconds=wait,
            why=list(dict.fromkeys(reasons)),
            depends_on=[v["id"] for v in deps],
            blocked_by=sorted(blocking),
            blocks=[],
            message_ids=messages[i],
            delegation_ids=delegates[i],
            forecast_ms=plan["end_ms"] - plan["start_ms"] if plan.get("forecast") == "observed" else None,
            estimated_micro=plan.get("estimated_micro"),
            until=stamp(due) if due else None,
            lane=plan.get("tool") or "local",
            position=None,
        )
    for pos, (*_, key) in enumerate(sorted(order), 1):
        rows[key]["position"] = pos
    for i, row in rows.items():
        for j in row["blocked_by"]:
            if j in rows:
                rows[j]["blocks"].append(i)
    return list(rows.values()), [
        dict(key=k, used=len(users[k]), limit=n) for k, n in sorted(limits.items())
    ]


def portfolio(tx):
    intakes.access(tx)
    queue, capacity = _queue(tx)
    readings = defaultdict(list)
    for t in tx.all("tasks"):
        if key := t["meta"].get("retrieval_id"):
            readings[key].append(t["id"])
    diagnostic = next(
        (r["meta"]["portfolio"] for r in reversed(tx.all("decisions")) if r["meta"].get("portfolio")),
        None,
    )
    return dict(
        watermark=tx.seq,
        at=stamp(tx.now),
        policy="legacy"
        if tx.settings.legacy_dispatch
        else "quick"
        if tx.settings.portfolio_quick
        else "bounded",
        queue=queue,
        usage=list(_charges(tx)),
        holds=list(_holds(tx)),
        todos=list(_todos(tx)),
        capacity=capacity,
        diagnostic=diagnostic,
        retrievals=[
            dict(id=r["id"], current=facets.current(tx, r), task_ids=readings[r["id"]])
            for r in tx.all("retrievals")
        ],
    )
