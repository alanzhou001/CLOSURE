"""Prepare a revocable, priced execution proposal from the owner's typed graph.

No grant, credential, executable, reservation or business object is created
during quoting. Admission, execution and the owner decision all check the
frozen packet again. The ordinary local CSV path is intentionally separate.
"""

import csv

from . import crew_tools as tools, dialogue, model_access, optimizer
from .core import DomainError, digest, fail, parse, require
from .chat_gateway import MAX_BODY

HINTS = {
    "compare": ("数据", "统计", "计算", "差异", "data", "analys", "calc"),
    "synthesis": ("报告", "写作", "汇报", "撰写", "综合", "report", "writer", "editor"),
    "extract": ("文献", "摘录", "资料", "reader", "extract"),
    "memo": ("报告", "撰写", "写作", "writer", "editor"),
    "study": ("复现", "计算", "统计", "科研", "replica", "research", "stat"),
    "patch": ("代码", "开发", "工程", "code", "engineer", "developer"),
    "inspect": ("审查", "复核", "评审", "review", "test"),
}
PRIOR = {
    "extract": 5500,
    "memo": 14000,
    "compare": 8500,
    "synthesis": 11000,
    "study": 12500,
    "patch": 30000,
    "inspect": 30000,
}


def capacities(settings):
    """One worker streams one bounded request at a time, including retries."""
    return {
        "project": min(settings.project_slots, settings.global_slots),
        "context": settings.work_context_bytes // MAX_BODY,
        **{"tool/" + t: n for t, n in settings.tool_slots.items()},
    }


def cost_estimate(d, method, calls, observed):
    # Retain the entire authorization ceiling. These estimates are only
    # for ordering and explaining otherwise eligible choices.
    tokens = {
        "patch": (1100, 360),
        "inspect": (1450, 420),
        "memo": (800, 360),
        "synthesis": (1000, 300),
        "study": (1200, 330),
    }.get(method, (800, 250))
    prior = (tokens[0] * d["input_price"] + tokens[1] * d["output_price"] + 999999) // 1000000
    typical, source = optimizer.forecast(observed, prior)
    return min(typical, d["ceiling_micro_usd"]) * calls, source


def allocations(tx, *, exclude=None):
    """Outstanding holds by connection, without double counting settled turns."""
    result = {}
    for row in tx.all("applications"):
        m = row["meta"]
        if not m.get("work") or m["status"] in ("stopped", "accepted"):
            continue
        for tid, fund in m["holds"].items():
            if tid == exclude:
                continue
            held = result.setdefault(fund["connection_id"], [0, 0])
            held[0] += fund["calls"]
            held[1] += fund["micro"]
    return result


def held(allocations, connection=None):
    if connection:
        return allocations.get(connection, (0, 0))
    return [sum(v[i] for v in allocations.values()) for i in (0, 1)]


def uncommitted(tx, items, conn=None, *, exclude=None):
    """Outstanding, unspent allocations cannot be used by chat or another job.

    Each call converts one hold to a permanent ledger debit under the same
    Kernel lock. Interrupted external calls retain their entire ceiling.
    """
    data = (conn or model_access.account(tx))["data"]
    used, amount = model_access.usage(items, digest(conn["id"]) if conn else None)
    calls, funds = held(allocations(tx, exclude=exclude), conn["id"] if conn else None)
    used += calls
    amount += funds
    return data["max_calls"] - used, data["max_micro_usd"] - amount


def candidates(draft):
    doc = bool(draft["reference"] or draft["material"])
    result = []
    for method, check in tools.METHODS.items():
        ok = method in ("synthesis", "memo", "inspect") or doc
        if method == "study":
            ok = ok and bool(draft["orchestration"].get("study"))
        if method in ("patch", "inspect"):
            ok = ok and bool(draft["orchestration"].get("engineering"))
        reason = tools.TOOLS[method] + " · " + check
        result.append(
            dict(name=method, eligible=ok, reason=reason if ok else "缺少获准的固定输入或方法参数。")
        )
    return result


def validate(tx, draft, file):
    from .intakes import issue

    o = draft["orchestration"]
    end = parse(o["until"])
    if end <= tx.now:
        issue("orchestration/until", "执行授权须有将来的截止时间。", "APPROVAL_STALE")
    if draft["valid_until"] and end > parse(draft["valid_until"]):
        issue("orchestration/until", "执行截止时间不能晚于材料有效期。")
    if len(set(o["pool"])) != len(o["pool"]) or any(not tx.find("identities", i) for i in o["pool"]):
        issue("orchestration/pool", "候选身份不存在或重复。")
    from .limited_delegation import validate as delegation

    delegation(draft)
    if draft["limit"] < len(draft["tasks"]) * (1 + o["retries"]) + int(bool(o.get("delegate"))):
        issue("limit", "请为每项任务留足获准返工的本地执行次数，或减少返工轮数。", "BUDGET_EXCEEDED")
    by_key = {t["key"]: t for t in draft["tasks"]}
    for i, t in enumerate(draft["tasks"]):
        method = t["method"]
        if method not in tools.METHODS:
            issue(
                f"tasks/{i}/method",
                "受控执行只接受已登记的模型工具，不能静默改用本地样例。",
                "SCOPE_DENIED",
            )
        parents = t["depends_on"]
        if method in ("synthesis", "inspect") and not parents:
            issue(f"tasks/{i}/depends_on", "该方法需要明确选择授权交接的前置任务。")
        if method == "inspect" and (len(parents) != 1 or by_key[parents[0]]["method"] != "patch"):
            issue(f"tasks/{i}/depends_on", "独立复核必须只依赖一项补丁。")
        if method == "synthesis" and (
            len(parents) > 4 or any(by_key[k]["method"] == "synthesis" for k in parents)
        ):
            issue(f"tasks/{i}/depends_on", "一次最多接收四份直接成果，不转发多层历史。")
        if method in ("compare", "study", "extract", "patch") and not file:
            issue("material", "该工具需要主动选择固定输入。")
        try:
            if method == "compare":
                tools.difference(file["text"], o["columns"])
            if method == "study":
                tools.reproduce(file["text"], o["study"])
            if method in ("patch", "inspect"):
                from .code_case import validate_case

                validate_case(tx, o["engineering"], file["text"])
        except (ArithmeticError, ValueError, KeyError, TypeError, csv.Error):
            issue("material", "输入与冻结口径不符。请核对列名、数据、单位与方法参数。")


def _rank(person, method):
    role = (person["name"] + " " + person["role"]).casefold()
    if any(w in role for w in HINTS[method]):
        return 0
    return 2 if person["coordinator"] else 1


def _routes(tx, o, items):
    routes = {}
    excluded = []
    limits = {}
    directory = sorted(tx.all("identities"), key=lambda r: r["id"])
    for row in directory:
        d = row["data"]
        if (o["pool"] and row["id"] not in o["pool"]) or row["meta"].get("temporary"):
            continue
        valid = []
        for route in ("primary", "backup"):
            cid = d[route + "_id"]
            reason = None
            if not cid:
                if route == "primary":
                    reason = "尚未分配主模型"
                else:
                    continue
            elif route == "backup" and not o["allow_backup"]:
                reason = "未允许备用模型"
            else:
                try:
                    conn = tx.get("connections", cid)
                    require(conn["data"].get("managed"), "SCOPE_DENIED")
                    dialogue.allowed(tx, conn, verified=True)
                    require(parse(conn["data"]["expires"]) >= parse(o["until"]), "SCOPE_DENIED")
                    limits[cid] = uncommitted(tx, items, conn)
                    if min(limits[cid]) <= 0:
                        reason = "可用额度不足"
                    else:
                        valid.append((route, conn))
                except DomainError:
                    reason = "连接失效、未探测或授权期不足"
            if reason:
                excluded.append(dict(name=d["name"], route=route, reason=reason))
        if valid:
            routes[row["id"]] = (row, valid)
    require(len(routes) <= 24, "INVALID_INPUT", "请把候选范围收窄至最多 24 个身份。")
    return routes, excluded, limits


def quote(tx, draft):
    o = draft["orchestration"]
    account = model_access.account(tx)
    until = parse(o["until"])
    require(
        until <= parse(account["data"]["expires"]), "SCOPE_DENIED", "请将执行截止时间设在账户有效期内。"
    )
    items = model_access.spent(tx)
    routes, excluded, limits = _routes(tx, o, items)
    if not routes and o.get("temporary_connection_id"):
        c = tx.get("connections", o["temporary_connection_id"])
        require(c["data"].get("managed") and parse(c["data"]["expires"]) >= until, "SCOPE_DENIED")
        dialogue.allowed(tx, c, verified=True)
        limits[c["id"]] = uncommitted(tx, items, c)
        routes["temporary"] = (None, [("primary", c)])
    require(routes, "SCOPE_DENIED", "没有可用的执行身份。请先设置模型、完成探测并为身份分配连接。")
    project = draft.get("target", {}).get("project_id")
    agents = tx.all("agents")
    free = min(
        12 - sum(a["data"]["state"] != "archived" for a in agents),
        10 - sum(a["data"]["home_project_id"] == project for a in agents),
    )
    require(free > 0, "SPAWN_LIMIT", "该项目累计执行身份上限为 10，全局活跃上限为 12。请检查团队席位。")
    remaining, room = uncommitted(tx, items)
    max_calls = min(o["max_calls"], remaining)
    costs = min(o["max_micro_usd"], room)
    require(costs > 0 and max_calls > 0, "BUDGET_EXCEEDED")
    modes = {}
    jobs = []
    repeats = o["retries"] + 1
    samples = {}
    prices = {}
    accepted = {
        r["data"]["request"]["target_run_id"] for r in tx.all("reviews") if r["data"]["status"] == "pass"
    }
    # Same connection, price revision and operation only. No payload,
    # model recommendation or rejected attempt is a forecast input.
    for row in tx.all("turns"):
        turn = row["data"]
        if turn["purpose"] != "execution" or turn["state"] != "completed" or not turn.get("run_id"):
            continue
        if turn["input_tokens"] is None or turn["output_tokens"] is None:
            continue
        conn = tx.get("connections", turn["connection_id"])
        run = tx.get("runs", turn["run_id"])
        if conn["version"] != turn["connection_version"] or run["id"] not in accepted:
            continue
        d = conn["data"]
        paid = (
            turn["input_tokens"] * d["input_price"] + turn["output_tokens"] * d["output_price"] + 999999
        ) // 1000000
        prices.setdefault((conn["id"], run["meta"]["method"]), []).append(paid)
    for r in tx.all("runs"):
        if r["id"] in accepted and r["meta"].get("service_ms") and r["meta"].get("route_id"):
            link = tx.get("connections", r["meta"]["route_id"])
            if not all(
                tx.get("turns", i)["data"]["connection_version"] == link["version"]
                for i in r["meta"].get("turn_ids", [])
            ):
                continue
            samples.setdefault((r["meta"]["route_id"], r["meta"]["method"]), []).append(
                r["meta"]["service_ms"]
            )
    for t in draft["tasks"]:
        key, method = t["key"], t["method"]
        opts = []
        bounds = capacities(tx.settings)
        tool = "tool/" + tools.TOOLS[method]
        require(min(bounds["context"], bounds.get(tool, 1), bounds["project"]) >= 1, "CAPACITY_BUSY")
        for ident, (person, choices) in routes.items():
            if t["assignee_id"] and t["assignee_id"] != ident:
                continue
            for route, conn in choices:
                d = conn["data"]
                calls = (1 if method in ("patch", "inspect") else 2) + int(route == "backup")
                delegate = bool(o.get("delegate") and method == "synthesis")
                if delegate and route == "backup":
                    continue
                count = calls * repeats + int(delegate)
                price = d["ceiling_micro_usd"] * count
                duration, basis = optimizer.forecast(samples.get((conn["id"], method), []), PRIOR[method])
                fit = _rank(person["data"], method) if person else 3
                estimate, cost_basis = cost_estimate(
                    d, method, calls + int(delegate), prices.get((conn["id"], method), [])
                )
                mode = optimizer.Mode(
                    ident,
                    conn["id"],
                    duration + int(delegate) * PRIOR["extract"],
                    price,
                    count,
                    (
                        "project",
                        "context",
                        "connection/" + conn["id"],
                        *((tool,) if tool in bounds else ()),
                    ),
                    fit + 10 * int(route == "backup"),
                    estimate,
                )
                if (
                    calls > max_calls
                    or price > costs
                    or (method in ("patch", "inspect") and route == "backup")
                ):
                    continue
                opts.append(mode)
                modes[key, mode] = (route, conn, basis, fit, cost_basis)
        require(opts, "SCOPE_DENIED", "没有满足指派、额度与工具条件的候选人。")
        jobs.append(optimizer.Job(key, tuple(t["depends_on"]), tuple(opts)))
    # Grouped totals constrain the sum of main and explicitly re-probed backup
    # attempts even if different connections have plenty of individual room.
    deadline = int((until - tx.now).total_seconds() * 1000)

    def compute(nodes):
        return optimizer.solve(
            nodes,
            limits=limits,
            ceiling=costs,
            deadline=deadline,
            capacity={k: v for k, v in capacities(tx.settings).items() if v > 0},
            objective=o["objective"],
            transfer=250,
            max_nodes=2000,
            call_limit=max_calls,
            max_workers=free,
            different=tuple(
                (t["key"], t["depends_on"][0])
                for t in draft["tasks"]
                if t["method"] == "inspect" or (t["method"] == "synthesis" and o.get("delegate"))
            ),
        )

    try:
        if o["mode"] == "solo":
            results = []
            for ident in routes:
                pool = [
                    optimizer.Job(j.key, j.parents, tuple(m for m in j.modes if m.worker == ident))
                    for j in jobs
                ]
                try:
                    results.append(compute(pool))
                except optimizer.NoSchedule:
                    pass
            if not results:
                raise optimizer.NoSchedule("solo")
            plan = min(
                results,
                key=lambda p: (
                    sum(s.mode.mismatch for s in p.slots),
                    p.estimated_cost if o["objective"] == "economy" else p.makespan,
                    p.estimated_cost,
                ),
            )
        else:
            plan = compute(jobs)
    except optimizer.NoSchedule as exc:
        if str(exc) == "search_limit":
            fail("SCOPE_DENIED", "搜索达到上限，无法证明是否可排。请收窄候选范围。")
        fail("BUDGET_EXCEEDED", "连接、任务总额度、人员或剩余时间不足，无法安排全部必需任务。")
    mapping = {t["key"]: t for t in draft["tasks"]}
    assignments = []
    for slot in plan.slots:
        m = slot.mode
        t = mapping[slot.key]
        route, conn, basis, fit, cost_basis = modes[slot.key, m]
        d = conn["data"]
        person = routes[m.worker][0]
        profile = person["data"] if person else dict(name="本次临时成员", role="本批次工具操作")
        assignments.append(
            dict(
                key=slot.key,
                method=t["method"],
                identity_id=person["id"] if person else None,
                identity_version=person["version"] if person else None,
                name=profile["name"],
                role=profile["role"],
                connection_id=conn["id"],
                connection_version=conn["version"],
                alias=d["alias"],
                route=route,
                model=d["model"],
                provider=d["provider"],
                price_revision=d["policy"],
                tool=tools.TOOLS[t["method"]],
                calls=m.calls,
                micro=m.micro,
                estimated_micro=m.estimated_cost,
                cost_basis=cost_basis,
                start_ms=slot.start,
                end_ms=slot.end,
                ready_ms=slot.ready,
                forecast=basis,
                reason="指定身份"
                if t["assignee_id"]
                else "岗位关键词匹配"
                if not fit
                else "在册可用，按时序与额度选择"
                if person
                else "在册无可用候选，须确认临时席位",
                eligible=len(next(j for j in jobs if j.key == slot.key).modes),
                handoffs=t["depends_on"] if t["method"] in ("synthesis", "inspect") else [],
            )
        )
    by_key = {a["key"]: a for a in assignments}
    for a in assignments:
        if a["method"] == "inspect":
            require(
                by_key[a["handoffs"][0]]["identity_id"] != a["identity_id"],
                "SCOPE_DENIED",
                "请指定与补丁作者不同的独立审查身份。",
            )
    return dict(
        assignments=assignments,
        excluded=excluded,
        account_version=account["version"],
        revision=tools.REVISION,
        until=o["until"],
        micro=plan.cost,
        calls=sum(s.mode.calls for s in plan.slots),
        makespan_ms=plan.makespan,
        optimal=plan.optimal and o["mode"] != "solo",
        explored=plan.explored,
        objective=o["objective"],
        mode=o["mode"],
        material=(draft["material"] or draft["reference"] or {}).get("sha256"),
    )
