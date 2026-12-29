"""Immutable review packets, compare-and-swap decisions and the approval boundary."""

from copy import deepcopy
from datetime import timedelta

from . import budget, intakes, project_changes
from .core import GLOBAL, digest, parse, ref, require, stamp

CAPS = (
    ("runtime", "deterministic.csv", "workbench_local"),
    ("policy", "deterministic.review", "workbench_verify"),
)


def limits(tx, draft):
    return project_changes.accounts(tx, draft)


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
    if "orchestration" in draft:
        from .orchestration import candidates as managed_candidates

        return managed_candidates(draft)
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
    add("multiple", False, "本次任务共用一位受限本地执行者。")
    return rows


def baseline(tx, draft, connection_id=None, *, direct=False):
    """Only scope-changing versions are inputs. No secret, file path or session token."""
    space, contact, executor, _ = intakes.references(tx, draft, complete=True)
    caps = capabilities(tx)
    accounts = limits(tx, draft)
    amendments = project_changes.allowances(
        tx, draft, accounts, can_extend=direct or "orchestration" in draft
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
    bound = dict(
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
    if direct or "orchestration" in draft:
        bound["budget_changes"] = amendments
    if "orchestration" in draft:
        from .orchestration import quote

        from .facets import pin

        if evidence := pin(tx, draft):
            bound["retrieval"] = evidence
        bound["work"] = quote(tx, draft)
    if target := draft.get("target"):
        if "orchestration" in draft and (mandate:=tx.find("mandates",target["project_id"])):
            # Include the exact reviewed grant, even for an append with no explicit flags.
            bound["mandate"]=ref(mandate)
        bound.update(
            target=project_changes.project_baseline(tx, draft), graph_revision=target["graph_revision"]
        )
    return bound


def assumptions(tx, draft):
    if "orchestration" in draft:
        mandate=tx.find("mandates",draft["target"]["project_id"]) if draft.get("target") else None
        hold=mandate["data"]["hold"] if mandate else draft["orchestration"].get("hold")
        return [
            ("批准后锁定成员、模型、工具与费用。等你放行后再开始执行，成果单独验收。"
             if hold
             else "批准后锁定成员、模型、工具与费用。由调度器自动执行，最终由你验收。"),
            ("指定成员的末端任务还会发送你选定的检索片段。仅限授权目的，私聊和未授权材料不随任务传递。"
             if draft["orchestration"].get("retrieval_id")
             else "向所列模型发送任务目标、选定工具的结果和明确授权的交接摘要。私聊历史、密钥与其他项目不随任务传递。"),
            "费用按每次请求上界预留。中断、失败和备用探测计入额度。模型无权改预算或扩大访问范围。",
            "可复算部分由独立检查器核对。其余标准转交人工，模型说明仍需你判断。",
        ]
    rows = [
        "建立一个项目和一个受限执行身份。运行与独立验收分开记录。",
        f"本地任务最多调用 {draft['limit']} 次。执行阶段最多 0 次模型调用，费用上限 $0。",
    ]
    if t := draft.get("target"):
        rows[0] = (
            f"向所选项目追加 {len(draft['tasks'])} 项任务，任务图 v{t['graph_revision']} → v{t['graph_revision'] + 1}。"
            "保留原目标、任务与验收证据。"
        )
        rows.append("新标准逐项验收。只有明确关联原目标的任务会增加其验收要求。")
    if not budget._find(tx, GLOBAL, "calls"):
        rows.append(f"首次创建本地全局次数账户，上限 {draft['limit']} 次。已有账户不会自动追加。")
    if not any(t["assignee_id"] for t in draft["tasks"]):
        rows.append("未指定执行人，将新建受限的本地执行身份。")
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
    source = row["data"]["source"]
    intakes.check_destination(source, draft, row["meta"]["draft"])
    intakes.validate(tx, draft)
    previous = tx.find("proposals", row["data"]["proposal_id"]) if row["data"]["proposal_id"] else None
    bound = baseline(tx, draft, turn and turn["data"]["connection_id"], direct=intakes.inline(source))
    if intakes.inline(source):
        bound["source"] = deepcopy(source)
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
        graph_revision=bound["graph_revision"],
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
    if target := draft.get("target"):
        data["target_id"] = target["project_id"]
    if changes := bound.get("budget_changes"):
        meta["budget_changes"] = changes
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
        d["graph_revision"] == p["graph_revision"] == m["baseline"]["graph_revision"]
        and d.get("target_id") == p.get("target_id") == m["draft"].get("target", {}).get("project_id")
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
        intakes.check_source(tx, row["data"]["source"])
        intakes.references(tx, p["draft"])
        intakes.change(tx, proposal, "returned")
        m.update(returned=dict(comment=p["comment"], draft=deepcopy(p["draft"]), at=stamp(tx.now)))
        row["meta"]["comment"] = p["comment"]
        intakes.record(tx, row, p["draft"])
        return proposal
    require(name == "proposal.approve_apply")
    intakes.check_source(tx, row["data"]["source"])
    draft = m["draft"]
    direct = intakes.inline(row["data"]["source"])
    intakes.check_destination(row["data"]["source"], draft)
    intakes.validate(tx, draft)
    route = m["baseline"]["route"]
    current = baseline(tx, draft, route[0]["id"] if route else None, direct=direct)
    if direct:
        current["source"] = row["data"]["source"]
    require(
        digest(current) == d["baseline"],
        "APPROVAL_STALE",
        "权限、执行能力、身份或预算已变化，请重新送审。",
    )
    require(
        p.get("budget_changes", []) == current.get("budget_changes", []) == m.get("budget_changes", []),
        "APPROVAL_STALE",
        "请逐项核对并确认本次本地执行额度的调整。",
    )
    if "work" in current:
        require(
            p.get("execution_digest") == digest(current["work"]),
            "APPROVAL_STALE",
            "请单独核对并批准此版本的模型、工具、出域范围与最高费用。",
        )
    else:
        require("execution_digest" not in p, "APPROVAL_STALE")
    from .commission import apply

    return apply(tx, row, proposal)
