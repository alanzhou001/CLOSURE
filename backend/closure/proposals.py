"""Immutable review packets, compare-and-swap decisions and the approval boundary."""

from copy import deepcopy
from datetime import timedelta

from . import budget, intakes
from .core import GLOBAL, digest, parse, ref, require, stamp

CAPS = (
    ("runtime", "deterministic.csv", "workbench_local"),
    ("policy", "deterministic.review", "workbench_verify"),
)


def limits(tx, draft):
    owners = [GLOBAL]
    if draft["space_id"]:
        owners.append(draft["space_id"])
    return [a for i in owners if (a := budget._find(tx, i, "calls"))]


def capabilities(tx):
    found = {}
    for kind, key, alias in CAPS:
        choices = [
            row
            for row in tx.all("capabilities")
            if row["data"]["mode"] == "simulated"
            and row["data"]["kind"] == kind
            and row["meta"]["config_ref"] == key
        ]
        choices.sort(key=lambda r: (r["data"]["alias"] != alias, not r["data"]["enabled"], r["id"]))
        row = next(iter(choices), None)
        if row:
            require(row["data"]["enabled"], "SCOPE_DENIED", "本地执行或验证能力已停用。")
        else:
            require(
                not any(
                    r["data"]["alias"] == alias
                    and r["data"]["kind"] == kind
                    and r["data"]["mode"] == "simulated"
                    for r in tx.all("capabilities")
                ),
                "SCOPE_DENIED",
                "本地能力别名冲突，请核对后重新送审。",
            )
        found[kind] = row
    return found


def candidates(tx, draft):
    rows = []

    def add(name, eligible, reason):
        rows.append(dict(name=name, eligible=eligible, reason=reason))

    file = intakes.material(tx, draft)
    from .verification import _values
    from csv import Error

    try:
        csv = bool(file and _values(file["text"].encode()))
    except (ValueError, Error):
        csv = False
    capabilities(tx)
    add("stats", csv, "本机计算 x 列样本数、整数和与均值。" if csv else "缺少表头 x 的单列整数 CSV。")
    add(
        "report",
        csv,
        "仅引用已验收的统计结果，列出样本数、总和与均值。" if csv else "未发现可追溯的统计输入。",
    )
    add("text_stats", bool(file), "本地核验行数、字符数与文件摘要。" if file else "缺少文本材料。")
    add("checklist", True, "生成本地核对清单，须由人复核，不能证明目标已经达成。")
    add("model.execute", False, "此处模型只能澄清与拟案，未获执行或工具权限。")
    add("external", False, "没有外部动作授权。")
    add("multiple", False, "首项目只绑定一位本地执行者。需多人时请拆分目标。")
    return rows


def baseline(tx, draft, connection_id=None):
    """Only scope-changing versions are inputs. No secret, file path or session token."""
    space, contact, executor, _ = intakes.references(tx, draft, complete=True)
    caps = capabilities(tx)
    accounts = limits(tx, draft)
    for account in accounts:
        if budget.available(account["data"]) < draft["limit"]:
            intakes.issue(
                "limit", "全局或空间剩余额度不足，请降低上限或调整本地预算。", "BUDGET_EXCEEDED", "budget"
            )
    route = []
    if connection_id:
        from . import model_access
        from .dialogue import allowed

        conn = tx.get("connections", connection_id)
        require(
            contact and connection_id in (contact["data"]["primary_id"], contact["data"]["backup_id"]),
            "SCOPE_DENIED",
            "接收人连接已变更。",
        )
        allowed(tx, conn, verified=True)
        route = [ref(conn), ref(model_access.account(tx))]
    return dict(
        space=ref(space) if space else None,
        recipient=ref(contact) if contact else None,
        executor=ref(tx.get("identities", executor)) if executor else None,
        epoch=tx.system["data"]["execution_epoch"],
        authorization=tx.system["meta"]["auth_epoch"],
        capabilities={k: ref(v) if v else None for k, v in caps.items()},
        budgets=[ref(r) for r in accounts],
        route=route,
        graph_revision=0,
        contract=1,
    )


def assumptions(tx, draft):
    rows = [
        "建立一个项目和一个受限执行身份。运行与独立验收分开记录。",
        f"本地任务最多调用 {draft['limit']} 次。执行阶段最多 0 次模型调用，费用上限 $0。",
    ]
    if not budget._find(tx, GLOBAL, "calls"):
        rows.append(f"首次创建本地全局次数账户，上限 {draft['limit']} 次。已有账户不会自动追加。")
    if not any(t["assignee_id"] for t in draft["tasks"]):
        rows.append("未指定执行人，将新建只负责本项目的本地执行身份。")
    if draft["material"] or draft["reference"]:
        rows.append("把已核对的固定输入保存为该项目的来源凭据。")
    if any(t["method"] == "report" for t in draft["tasks"]):
        rows.append("短报告必须列出已验收的样本数、总和与一位小数均值。")
    if any(t["method"] == "checklist" for t in draft["tasks"]):
        rows.append("清单只列出待办，需人工核对。")
    from .verification import CALCULATION, TRACEABILITY

    automatic = {
        "stats": CALCULATION,
        "report": TRACEABILITY,
        "text_stats": {"文本计数正确"},
        "checklist": set(),
    }
    for criterion in draft["criteria"]:
        if any(
            criterion["key"] in t["covers"] and criterion["text"].strip() not in automatic[t["method"]]
            for t in draft["tasks"]
        ):
            rows.append("标准 " + criterion["key"] + " 需要人工复核。")
    return rows


def signature(data, meta):
    return digest(
        {
            k: data[k]
            for k in (
                "intake_id",
                "number",
                "baseline",
                "graph_revision",
                "origin",
                "turn_id",
                "created_at",
                "expires_at",
            )
        }
        | {k: meta[k] for k in ("draft", "comment", "diff", "candidates", "assumptions", "note")}
    )


def build(tx, row, draft, *, turn=None, note=""):
    """All fallible validation precedes mutation. The provider may return malformed results."""
    intakes.validate(tx, draft)
    previous = tx.find("proposals", row["data"]["proposal_id"]) if row["data"]["proposal_id"] else None
    bound = baseline(tx, draft, turn and turn["data"]["connection_id"])
    now = tx.now
    until = now + timedelta(hours=24)
    if draft["valid_until"]:
        until = min(until, parse(draft["valid_until"]))
    data = dict(
        intake_id=row["id"],
        number=previous["data"]["number"] + 1 if previous else 1,
        state="pending",
        origin="model" if turn else "manual",
        turn_id=turn["id"] if turn else None,
        baseline=digest(bound),
        graph_revision=0,
        created_at=stamp(now),
        expires_at=stamp(until),
        project_id=None,
    )
    before = previous["meta"]["draft"] if previous else row["meta"]["history"][0]["draft"]
    meta = dict(
        draft=deepcopy(draft),
        baseline=bound,
        comment=row["meta"].get("comment"),
        diff=intakes.changes(before, draft),
        candidates=candidates(tx, draft),
        assumptions=assumptions(tx, draft),
        note=note,
    )
    data["digest"] = signature(data, meta)
    if previous and previous["data"]["state"] == "pending":
        intakes.change(tx, previous, "superseded")
    proposal = tx.add("proposals", data, meta)
    row["data"]["proposal_id"] = proposal["id"]
    intakes.record(tx, row, draft, "review")
    return proposal


def submit(tx, row, p):
    current = row["data"]["proposal_id"]
    require(current == p["prior_id"], "STALE_VERSION")
    previous = tx.get("proposals", current) if current else None
    require(p["prior_digest"] == (previous and previous["data"]["digest"]), "STALE_VERSION")
    return build(tx, row, p["draft"])


def expire(tx, row, proposal):
    intakes.change(tx, proposal, "expired")
    intakes.change(tx, row, "draft")
    proposal["meta"]["decision_at"] = stamp(tx.now)


def expire_due(tx):
    if not tx.settings.m4:
        return
    for proposal in tx.all("proposals"):
        d = proposal["data"]
        if d["state"] == "pending" and parse(d["expires_at"]) <= tx.now:
            expire(tx, tx.get("intakes", d["intake_id"]), proposal)


def decide(tx, row, name, p, version):
    tx.check_version(row, p["intake_version"])
    require(
        row["data"]["state"] == "review" and row["data"]["proposal_id"] == p["proposal_id"],
        "STALE_VERSION",
    )
    proposal = tx.get("proposals", p["proposal_id"])
    d, m = proposal["data"], proposal["meta"]
    tx.check_version(proposal, version)
    require(d["state"] == "pending" and d["intake_id"] == row["id"], "APPROVAL_STALE")
    require(
        d["graph_revision"] == p["graph_revision"] == 0
        and p["baseline"] == d["baseline"] == digest(m["baseline"])
        and p["digest"] == d["digest"] == signature(d, m)
        and row["data"]["draft_digest"] == digest(m["draft"]),
        "APPROVAL_STALE",
        "方案已变化，请重新核对。",
    )
    if name == "proposal.expire":
        expire(tx, row, proposal)
        return proposal
    until = parse(d["expires_at"])
    require(until > tx.now, "APPROVAL_STALE", "方案已过期，请重新送审。")
    tx.guard(lambda: require(tx.now < until, "APPROVAL_STALE"))
    if name == "proposal.return":
        intakes.references(tx, p["draft"])
        intakes.change(tx, proposal, "returned")
        m.update(returned=dict(comment=p["comment"], draft=deepcopy(p["draft"]), at=stamp(tx.now)))
        row["meta"]["comment"] = p["comment"]
        intakes.record(tx, row, p["draft"])
        return proposal
    require(name == "proposal.approve_apply")
    intakes.check_source(tx, row["data"]["source"])
    draft = m["draft"]
    intakes.validate(tx, draft)
    route = m["baseline"]["route"]
    current = baseline(tx, draft, route[0]["id"] if route else None)
    require(
        digest(current) == d["baseline"],
        "APPROVAL_STALE",
        "权限、执行能力、身份或预算已变化，请重新送审。",
    )
    from .commission import apply

    return apply(tx, row, proposal)
