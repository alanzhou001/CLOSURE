"""Owner-only work in progress. Drafts and proposed graphs do not create runtime resources."""

import re
from copy import deepcopy

from . import knowledge, crew_tools
from .verification import DETAILED_REPORT
from .contract import STATES
from .core import DomainError, digest, fail, parse, require, stamp

METHODS = {
    **crew_tools.METHODS,
    "stats": "计算正确",
    "report": DETAILED_REPORT,
    "text_stats": "文本计数正确",
    "checklist": "人工核对清单",
}
KEY = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,63}")


def issue(pointer, message, code="INVALID_INPUT", rule="invalid"):
    fail(code, message, issues=[dict(pointer="/payload/draft/" + pointer, rule=rule, message=message)])


def access(tx):
    require(tx.settings.m4, "FEATURE_DISABLED")
    require(tx.actor["role"] == "O" and tx.session_id and tx.actor.get("_hash"), "SCOPE_DENIED")


def get(tx, intake_id):
    access(tx)
    row = tx.get("intakes", intake_id)
    require(row["meta"]["owner_id"] == tx.actor["id"], "NOT_FOUND")
    return row


def running(tx, row):
    return next(
        (
            t
            for t in tx.all("turns")
            if t["data"].get("intake_id") == row["id"] and t["data"]["state"] in ("queued", "running")
        ),
        None,
    )


def change(tx, row, target):
    data = row["data"]
    state = data["state"]
    name = "IntakeState" if row["kind"] == "intakes" else "ProposalState"
    if state != target:
        require(target in STATES[name][state], "INVALID_TRANSITION")
        tx.touch(row)["data"]["state"] = target
    if row["kind"] == "intakes":
        tx.touch(row)["data"]["updated_at"] = stamp(tx.now)


def changes(before, after):
    """Stable field paths include key additions, removals, content edits and reorderings."""
    result = []
    for name, value in after.items():
        if before.get(name) == value:
            continue
        if name not in ("criteria", "tasks"):
            result.append("/" + name)
            continue
        previous = before.get(name, [])
        if [r["key"] for r in previous] != [r["key"] for r in value]:
            result.append("/" + name)
        for idx in range(max(len(previous), len(value))):
            path = f"/{name}/{idx}"
            if idx >= min(len(previous), len(value)):
                result.append(path)
                continue
            result.extend(
                path + "/" + field for field in value[idx] if value[idx][field] != previous[idx][field]
            )
    return result


def inline(source):
    return bool(source and "thread_version" in source)


def check_source(tx, source, *, owner=None, opening=False):
    if source is None:
        return
    thread = tx.find("conversations", source["conversation_id"])
    handoff = thread and thread["meta"].get("handoff")
    turn = source["source_turn_id"] and tx.find("turns", source["source_turn_id"])
    if inline(source):
        require(
            thread
            and thread["meta"]["owner_id"] == (owner or tx.actor["id"])
            and thread["data"]["identity_id"] == source["identity_id"]
            and not thread["data"]["space_id"],
            "NOT_FOUND",
        )
        require(
            tx.get("identities", source["identity_id"])["data"]["coordinator"],
            "SCOPE_DENIED",
            "当前总协调者已变更，不能以原身份继续授权。",
        )
        if source["source_turn_id"]:
            require(
                turn
                and turn["data"]["conversation_id"] == thread["id"]
                and turn["data"]["state"] == "completed",
                "SNAPSHOT_STALE",
            )
        if opening:
            tx.check_version(thread, source["thread_version"])
            require(
                not any(
                    t["data"]["conversation_id"] == thread["id"]
                    and t["data"]["state"] in ("queued", "running")
                    for t in tx.all("turns")
                ),
                "CAPACITY_BUSY",
            )
            # Reserve this starting point once. Later discussion never changes a saved packet.
            tx.touch(thread)
        return
    if not (
        thread
        and thread["meta"]["owner_id"] == (owner or tx.actor["id"])
        and thread["data"]["identity_id"] == source["identity_id"]
        and handoff
        and handoff["source_turn_id"] == source["source_turn_id"]
        and handoff["prepared_at"] == source["prepared_at"]
        and turn
        and turn["data"]["conversation_id"] == thread["id"]
        and turn["data"]["state"] == "completed"
    ):
        fail(
            "SNAPSHOT_STALE",
            "会话委托已更新，请重新选择。",
            issues=[dict(pointer="/payload/source", rule="source", message="请核对原始会话和委托版本。")],
        )
    space_id = thread["data"]["space_id"]
    if space_id:
        space = tx.get("spaces", space_id)
        require(
            space["data"]["state"] == "active"
            and space["data"].get("contact_id") == source["identity_id"],
            "SCOPE_DENIED",
            "原会话的空间接收人已改变。",
        )


def material(tx, draft):
    file, pin = draft["material"], draft["reference"]
    if draft["valid_until"]:
        deadline = parse(draft["valid_until"])
        if deadline <= tx.now:
            issue("valid_until", "材料已过期，请重新选择或确认有效期。", "SNAPSHOT_STALE", "expired")
        tx.guard(lambda: require(tx.now < deadline, "SNAPSHOT_STALE"))
    if file and pin:
        issue("reference", "同一任务只能选一份固定输入。")
    if pin:
        item = tx.find("knowledge", pin["item_id"])
        if not item or item["data"]["visibility"] != "global":
            issue(
                "reference",
                "委托只能引用已验收的全局知识或主动选择的本地材料。",
                "SCOPE_DENIED",
                "visibility",
            )
        version = tx.find("knowledge_versions", pin["version_id"])
        if not (
            version
            and version["data"]["item_id"] == item["id"]
            and item["data"]["head_accepted_id"] == version["id"]
            and version["version"] == pin["version"]
            and version["data"]["status"] == "accepted"
            and version["data"]["sha256"] == pin["sha256"]
        ):
            issue("reference", "所选知识版本已失效，请重新选择。", "SNAPSHOT_STALE", "revision")
        file = dict(name="reference.txt", text=version["data"]["body"], sha256=pin["sha256"])
    try:
        return knowledge.conversation_file(file, intake=True)
    except DomainError as exc:
        issue(
            "reference" if pin else "material",
            exc.message if exc.message != exc.code else "文件摘要与内容不符。",
            exc.code,
            "material",
        )


def person(tx, ident, path):
    value = tx.find("identities", ident)
    if not value or value["meta"].get("temporary"):
        issue(path, "身份不存在或无权使用，请重新选择。", "SCOPE_DENIED", "identity")
    return value


def check_destination(source, draft, previous=None):
    if inline(source):
        require(
            draft["receiver"] == "coordinator" and draft["identity_id"] == source["identity_id"],
            "SCOPE_DENIED",
            "私聊委托只能由当前对话的总协调者拟案。",
        )
    else:
        require("target" not in draft, "SCOPE_DENIED", "请在总协调者私聊中选择追加项目。")
    if previous:
        require(
            previous.get("target", {}).get("project_id") == draft.get("target", {}).get("project_id"),
            "SCOPE_DENIED",
            "已保存的委托不能改投其他项目。请在私聊内另起一份。",
        )


def references(tx, draft, *, complete=False):
    """Even permissive saves cannot smuggle a tool or an unauthorized reference."""
    space = tx.find("spaces", draft["space_id"]) if draft["space_id"] else None
    if draft["space_id"] and (not space or space["data"]["state"] != "active"):
        issue("space_id", "空间不可用，请重新选择。", "SCOPE_DENIED", "space")
    mode, ident = draft["receiver"], draft["identity_id"]
    recipient = person(tx, ident, "identity_id") if ident else None
    if mode == "manual" and ident:
        issue("identity_id", "手工模式无需指定拟案人。")
    if mode != "manual" and not ident and complete:
        issue("identity_id", "请指定真实的接收人。")
    if (
        mode == "space"
        and (ident or complete)
        and (not space or space["data"].get("contact_id") != ident)
    ):
        issue("identity_id", "请重新核对空间接收人。", "SCOPE_DENIED", "contact")
    if mode == "coordinator" and recipient and not recipient["data"]["coordinator"]:
        issue("identity_id", "当前总协调者已变化。", "SCOPE_DENIED", "coordinator")
    owners = set()
    for j, task in enumerate(draft["tasks"]):
        assigned = task["assignee_id"]
        if assigned:
            person(tx, assigned, f"tasks/{j}/assignee_id")
            owners.add(assigned)
        if task["method"] and task["method"] not in METHODS:
            issue(f"tasks/{j}/method", "执行方法不在本地授权目录中。", "SCOPE_DENIED", "method")
    if "orchestration" in draft:
        if target := draft.get("target"):
            from . import project_changes

            project_changes.destination(tx, draft)
            require(target["executor_id"] is None, "SCOPE_DENIED", "请在各项任务中选择执行人。")
        return space, recipient, None, material(tx, draft)
    if any(t["method"] in crew_tools.METHODS for t in draft["tasks"]):
        issue("tasks", "该方法须单独启用受控执行。", "SCOPE_DENIED")
    if complete and len(owners) > 1:
        issue("tasks", "当前首项目只支持一个执行身份，请统一指派。", "SCOPE_DENIED", "executor")
    if target := draft.get("target"):
        from . import project_changes

        project_changes.destination(tx, draft)
        require(
            all(t["assignee_id"] == target["executor_id"] for t in draft["tasks"]),
            "SCOPE_DENIED",
            "任务指派与本次追加的执行身份不符。",
        )
        if target["executor_id"]:
            person(tx, target["executor_id"], "target/executor_id")
        return space, recipient, target["executor_id"], material(tx, draft)
    return space, recipient, next(iter(owners), None), material(tx, draft)


def validate(tx, draft):
    """Validate the complete graph before recording a proposal or creating any entity."""
    _, _, _, file = references(tx, draft, complete=True)
    for key, name in [("goal", "目标"), ("project_name", "项目名"), ("space_name", "新空间名称")]:
        if key == "space_name" and draft["space_id"]:
            continue
        if not draft[key].strip():
            issue(key, "请填写" + name + "。")
    groups = {}
    for name in ("criteria", "tasks"):
        items = draft[name]
        if not items:
            issue(name, "请填写至少一条验收标准。" if name == "criteria" else "请填写至少一项任务。")
        keys = {}
        for j, value in enumerate(items):
            k = value["key"]
            if not KEY.fullmatch(k) or k.startswith("local.") or k in keys:
                issue(f"{name}/{j}/key", "编号需以英文字符开头、在组内唯一，且不能使用 local. 前缀。")
            field = "text" if name == "criteria" else "objective"
            if not value[field].strip():
                issue(
                    f"{name}/{j}/{field}",
                    "验收标准不能为空。" if name == "criteria" else "任务内容不能为空。",
                )
            keys[k] = j
        groups[name] = keys
    tasks = draft["tasks"]
    visiting = set()
    done = set()

    def visit(i):
        if i in done:
            return
        visiting.add(i)
        for j, k in enumerate(tasks[i]["depends_on"]):
            path = f"tasks/{i}/depends_on/{j}"
            if k not in groups["tasks"] or tasks[i]["depends_on"].count(k) > 1:
                issue(path, "引用了不存在或重复的前置任务。")
            target = groups["tasks"][k]
            if target in visiting:
                issue(path, "任务依赖形成环，请移除循环依赖。", "GRAPH_CYCLE", "cycle")
            visit(target)
        visiting.remove(i)
        done.add(i)

    for j in range(len(tasks)):
        visit(j)
    mapped = set()
    for j, t in enumerate(tasks):
        for x, key in enumerate(t["covers"]):
            if key not in groups["criteria"] or key in t["covers"][:x]:
                issue(f"tasks/{j}/covers/{x}", "验收编号不存在或映射重复。")
            mapped.add(key)
    for key, j in groups["criteria"].items():
        if key not in mapped:
            issue(f"criteria/{j}/key", "每条必需标准都要映射到任务。", "INVALID_INPUT", "unmapped")
    connected = {t["key"] for t in tasks if t["covers"]}
    for _ in tasks:
        connected.update(dep for t in tasks if t["key"] in connected for dep in t["depends_on"])
    for j, t in enumerate(tasks):
        if t["key"] not in connected:
            issue(
                f"tasks/{j}/covers",
                "该任务既未覆盖验收标准，也不是其他验收任务的前置。",
                "INVALID_INPUT",
                "orphan",
            )
        kind = t["method"]
        if kind not in METHODS:
            issue(f"tasks/{j}/method", "请选择执行方法。")
        if kind in ("stats", "text_stats") and not file:
            issue("material", "计算前请提供一份固定输入。")
        if kind == "stats":
            from .verification import _values
            from csv import Error

            try:
                _values(file["text"].encode())
            except (ValueError, Error):
                issue("material", "统计需要表头为 x 的单列整数 CSV，且至少包含一行数据。")
        if kind == "report":
            deps = t["depends_on"]
            if len(deps) != 1 or tasks[groups["tasks"][deps[0]]]["method"] != "stats":
                issue(f"tasks/{j}/depends_on", "可追溯报告必须依赖唯一一项均值统计。")
    if "orchestration" in draft:
        from .orchestration import validate as validate_execution

        validate_execution(tx, draft, file)
    if draft["limit"] < len(tasks):
        issue("limit", "本地执行次数上限低于任务数。", "BUDGET_EXCEEDED", "limit")
    if "target" in draft:
        from .project_changes import validate_links

        validate_links(tx, draft)


def record(tx, row, draft, state="draft"):
    m, d = row["meta"], row["data"]
    old = m.get("draft")
    if old != draft:
        d["revision"] += 1
        d["draft_digest"] = digest(draft)
        m["history"].append(
            dict(
                revision=d["revision"],
                updated_at=stamp(tx.now),
                digest=d["draft_digest"],
                diff=changes(old or {}, draft),
                draft=deepcopy(draft),
            )
        )
        m["draft"] = deepcopy(draft)
    d["display_name"] = draft["project_name"]
    d.update({field: draft[field] for field in ("receiver", "identity_id", "space_id")})
    if "target" in draft:
        d["target_id"] = draft["target"]["project_id"]
    m.pop("last_error", None)
    change(tx, row, state)


def detail(tx, intake_id, proposal_id=None):
    row = get(tx, intake_id)
    m, d = row["meta"], row["data"]
    review = None
    if ident := proposal_id or d["proposal_id"]:
        p = tx.get("proposals", ident)
        require(p["data"]["intake_id"] == row["id"], "NOT_FOUND")
        review = dict(
            id=p["id"],
            version=p["version"],
            data=p["data"],
            **{
                key: p["meta"][key]
                for key in ("draft", "comment", "diff", "candidates", "assumptions", "note")
            },
        )
        if plan := p["meta"]["baseline"].get("work"):
            review.update(work=plan, execution_digest=digest(plan))
        if amendments := p["meta"].get("budget_changes"):
            review["budget_changes"] = amendments
    receipt = next(
        (
            app
            for app in tx.all("applications")
            if app["data"]["intake_id"] == row["id"]
            and app["meta"].get("work")
            and (not proposal_id or app["data"]["proposal_id"] == proposal_id)
        ),
        None,
    )
    from .handback import record as delivery

    return dict(
        **({"delivery": delivery(tx, receipt)} if receipt else {}),
        intake_id=row["id"],
        version=row["version"],
        data=d,
        draft=m["draft"],
        question=m.get("question"),
        clarifications=m.get("clarifications", []),
        comment=m.get("comment"),
        review=review,
        history=[{k: v for k, v in h.items() if k != "draft"} for h in m["history"][-100:]],
        initial=m["history"][0]["draft"],
        last_error=m.get("last_error"),
    )


def command(tx, name, p, version):
    access(tx)
    if name in ("intake.open", "proposal.create"):
        draft = p["draft"]
        check_source(tx, p["source"], opening=True)
        check_destination(p["source"], draft)
        if p["source"]:
            require(
                not any(r["data"]["source"] == p["source"] for r in tx.all("intakes")),
                "STALE_VERSION",
                "这份委托已经保存，请从会话中继续。",
            )
        references(tx, draft)
        row = tx.add(
            "intakes",
            dict(state="draft", revision=0, proposal_id=None, project_id=None, source=p["source"]),
            dict(owner_id=tx.actor["id"], history=[]),
        )
        if p["source"] and not inline(p["source"]):
            thread = tx.get("conversations", p["source"]["conversation_id"])
            record(tx, row, dict(draft, goal=thread["meta"]["handoff"]["intent"]))
        record(tx, row, draft)
        if name == "proposal.create":
            from .proposals import build

            tx.id_map["intake"] = row["id"]
            return build(tx, row, draft)
        return row
    row = get(tx, p["intake_id"])
    if name == "intake.cancel":
        from .dialogue import cancel

        work = tx.get("turns", p["turn_id"])
        tx.check_version(work, version)
        require(work["data"].get("intake_id") == row["id"], "SCOPE_DENIED")
        cancel(tx, work)
        return work
    require(not running(tx, row), "CAPACITY_BUSY", "当前正在拟案，请等待回执或中止。")
    if "draft" in p:
        check_destination(row["data"]["source"], p["draft"], row["meta"]["draft"])
    if name.startswith("proposal.") and name != "proposal.submit":
        from .proposals import decide

        return decide(tx, row, name, p, version)
    tx.check_version(row, version)
    require(row["data"]["state"] != "applied", "INVALID_TRANSITION")
    check_source(tx, row["data"]["source"])
    if name == "proposal.submit":
        from .proposals import submit

        return submit(tx, row, p)
    require(row["data"]["state"] in ("draft", "clarifying"), "INVALID_TRANSITION")
    if name == "intake.plan":
        from .planner_gateway import enqueue

        return enqueue(tx, row, p)
    require(name == "intake.save")
    references(tx, p["draft"])
    record(tx, row, p["draft"], "clarifying" if row["data"]["state"] == "clarifying" else "draft")
    return row
