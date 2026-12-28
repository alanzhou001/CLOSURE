"""Owner-selected project additions. No model output can select a destination or enlarge access."""

from . import budget, decision, goals, intakes, verification
from .core import GLOBAL, ref, require


def destination(tx, draft):
    t = draft["target"]
    pid = t["project_id"]
    project = tx.find("projects", pid)
    if not project or not tx.scope_active(pid):
        intakes.issue("target", "项目、目标或空间已停用或不存在。", "SCOPE_DENIED")
    space, mission, _ = tx.ancestors(pid)
    graph = tx.get("graphs", pid)
    require(
        mission["id"] == t["mission_id"]
        and draft["space_id"] == space["id"]
        and draft["project_name"] == project["data"]["name"]
        and not draft["space_name"],
        "SCOPE_DENIED",
        "请核对追加项目及所属空间。追加不能改名或迁移项目。",
    )
    if not (
        t["project_version"] == project["version"]
        and t["graph_revision"] == project["data"]["graph_revision"] == graph["data"]["revision"]
        and t["criteria_version"]
        == mission["data"]["criteria_version"]
        == graph["data"]["criteria_version"]
    ):
        intakes.issue(
            "target", "项目、任务图或验收标准已更新，请核对新基线后重新送审。", "APPROVAL_STALE"
        )
    for tid in t["after_task_ids"]:
        require(tid in graph["data"]["nodes"], "SCOPE_DENIED", "前置任务不在目标项目的当前任务图中。")
        r = tx.get("tasks", tid)["data"]
        require(
            r["project_id"] == pid and not r["stale"] and r["state"] not in ("cancelled", "failed"),
            "SNAPSHOT_STALE",
            "所选前置任务已失效，请重新选择。",
        )
    return project, mission, graph


def validate_links(tx, draft):
    project, mission, graph = destination(tx, draft)
    target = draft["target"]
    tasks = {r["key"]: r for r in draft["tasks"]}
    obligations = {r["key"]: r["text"] for r in mission["data"]["acceptance"]}
    if len(tasks) + len(graph["data"]["nodes"]) > 100:
        intakes.issue("tasks", "追加后任务图超过 100 个节点。", "SPAWN_LIMIT")
    links = {}
    for link in target["mappings"]:
        key, criterion = link["task_key"], link["criterion_key"]
        if key not in tasks or criterion not in obligations:
            intakes.issue("tasks", "追加任务或原目标标准不存在，请重新选择映射。")
        if criterion in project["meta"].get("retired_responsibilities", {}):
            intakes.issue("tasks", "已执行过的退回责任必须由其后继承接，不能用追加替换。")
        links.setdefault(key, []).append(obligations[criterion])
    criteria = {r["key"]: r["text"] for r in draft["criteria"]}
    # Local checks must never change the method selected by the approved packet.
    reserved = {
        **dict.fromkeys(verification.CALCULATION, "stats"),
        **dict.fromkeys(verification.TRACEABILITY, "report"),
        **{v: k for k, v in intakes.METHODS.items()},
    }
    for t in tasks.values():
        checks = [criteria[key] for key in t["covers"]] + links.get(t["key"], [])
        if any(reserved.get(text.strip(), t["method"]) != t["method"] for text in checks):
            intakes.issue("tasks", "所选标准与追加任务的执行方法不符，请核对映射。")


def quiet(tx, pid):
    # Rewriting a graph would otherwise cancel leases or invalidate an open review.
    require(
        not any(
            tx.project(r) == pid and r["data"]["state"] in ("queued", "running") for r in tx.all("runs")
        )
        and not any(tx.project(r) == pid and r["data"]["unresolved"] for r in tx.all("reconciliations")),
        "CAPACITY_BUSY",
        "项目有在途执行或待核对结果。请稍后在本会话重试。",
    )
    for tid in tx.get("graphs", pid)["data"]["nodes"]:
        task = tx.get("tasks", tid)
        require(
            task["data"]["state"] not in ("running", "verifying")
            and not task["meta"].get("verification_job_id")
            and not task["meta"].get("recovery_point_id"),
            "CAPACITY_BUSY",
            "项目有待验收或恢复的任务，追加不能中断这些工作。",
        )
        require(
            not task["data"]["stale"]
            and (task["data"]["state"] != "succeeded" or goals.current_proof(tx, task)),
            "SNAPSHOT_STALE",
            "现有任务或证据已失效，请先处理原任务。",
        )


def executor(tx, target):
    """A missing choice creates a new restricted local identity, never an implicit regrant."""
    pid, identity = target["project_id"], target["executor_id"]
    if not identity:
        return None
    link = next(
        (
            row
            for row in tx.all("participations")
            if row["data"]["project_id"] == pid
            and row["data"]["identity_id"] == identity
            and row["data"]["state"] == "active"
        ),
        None,
    )
    require(link, "SCOPE_DENIED", "执行身份没有本项目的有效参与关系。")
    agent = tx.get("agents", link["data"]["agent_id"])
    decision._authorized_agent(tx, agent)
    spec = tx.get("agent_specs", agent["data"]["current_spec_id"])["data"]["spec"]
    require(
        agent["data"]["home_project_id"] == pid
        and not agent["data"]["parent_id"]
        and not spec["model_id"]
        and not spec["fallback_model_ids"]
        and not spec["tool_ids"]
        and not spec["skill_ids"]
        and not spec["limits"]["can_spawn"]
        and spec["context_scope_ids"] == [pid],
        "SCOPE_DENIED",
        "已有执行身份不符合受限本地执行要求，可选择新建本地执行身份。",
    )
    for field, config, actions in (
        ("runtime_id", "deterministic.csv", ["runtime.execute"]),
        ("policy_id", "deterministic.review", ["context.read", "artifact.read", "artifact.upload"]),
    ):
        cap = tx.get("capabilities", spec[field])
        require(
            cap["meta"]["config_ref"] == config
            and cap["data"]["mode"] == "simulated"
            and all(tx.allowed(agent["id"], pid, action, cap["id"]) for action in actions),
            "SCOPE_DENIED",
            "项目执行权限不足或已撤回，不能自动恢复。",
        )
    decision._runtime(tx, spec["runtime_id"])
    return agent


def project_baseline(tx, draft):
    project, mission, graph = destination(tx, draft)
    agent = executor(tx, draft["target"])
    return dict(
        project=ref(project),
        mission=ref(mission),
        graph=ref(graph),
        agent=ref(agent) if agent else None,
        criteria_version=mission["data"]["criteria_version"],
        predecessors=[ref(tx.get("tasks", tid)) for tid in draft["target"]["after_task_ids"]],
    )


def accounts(tx, draft):
    owners = [GLOBAL]
    if draft["space_id"]:
        owners.append(draft["space_id"])
    if t := draft.get("target"):
        owners.extend([t["mission_id"], t["project_id"]])
        if agent := executor(tx, t):
            owners.append(agent["id"])
    return [a for i in owners if (a := budget._find(tx, i, "calls"))]


def outstanding(tx):
    """Account for previously commissioned, unstarted tasks sharing a local allowance.

    A queued/running task already has a budget reservation. Never count it twice or
    turn this forecast into a new reservation, grant or spend.
    """
    from collections import Counter

    demand = Counter()
    for receipt in tx.all("applications"):
        batch = receipt["data"]
        pid = batch["project_id"]
        if not tx.scope_active(pid):
            continue
        live = tx.get("graphs", pid)["data"]["nodes"]
        if receipt["meta"].get("status") == "stopped":
            continue
        for tid in receipt["meta"].get("mapping", {}).values() or batch["task_ids"]:
            if tid not in live:
                continue
            data = tx.get("tasks", tid)["data"]
            if (
                data["state"] in ("pending", "ready", "blocked")
                and not data["stale"]
                and not data["execution_rounds"]
            ):
                demand.update(
                    [
                        GLOBAL,
                        batch["space_id"],
                        batch["mission_id"],
                        pid,
                        data.get("assigned_agent_id") or batch["agent_id"],
                    ]
                )
    return demand


def allowances(tx, draft, limits, *, can_extend):
    """Describe exact local shortfalls. Frozen or individual agent caps cannot be raised here."""
    changes = []
    due = outstanding(tx) if can_extend and limits else {}
    for a in limits:
        d = a["data"]
        free = max(0, budget.available(d) - due.get(d["scope"]["id"], 0))
        missing = draft["limit"] - free
        if missing <= 0:
            continue
        scope = d["scope"]["kind"]
        if not can_extend or d["frozen"] or d["excess"] or d["unsettled"] or scope == "agent":
            intakes.issue(
                "limit", "本地次数不足或账户冻结，请核对预算和待结记录。", "BUDGET_EXCEEDED", "budget"
            )
        changes.append(
            dict(
                account_id=a["id"],
                scope=scope,
                old_limit=d["limit_amount"],
                new_limit=d["limit_amount"] + missing,
            )
        )
    return changes


def increase(tx, changes, submit):
    for item in changes:
        row = tx.get("budgets", item["account_id"])
        body = {k: row["data"][k] for k in ("unit", "mode", "scope", "parent_id")}
        submit(
            tx,
            "budget.configure",
            dict(body, account_id=row["id"], limit_amount=item["new_limit"]),
            row["version"],
        )


def graph_inputs(tx, draft, tasks, edges):
    target = draft["target"]
    graph = tx.get("graphs", target["project_id"])["data"]
    mappings = {m["criterion_key"]: list(m["targets"]) for m in graph["mappings"]}
    for item in target["mappings"]:
        mappings.setdefault(item["criterion_key"], []).append("task." + item["task_key"])
    standards = {c["key"]: c["text"] for c in draft["criteria"]}
    for t, spec in zip(draft["tasks"], tasks, strict=True):
        spec["criteria"] = list(dict.fromkeys([*spec["criteria"], *(standards[c] for c in t["covers"])]))
        if not t["depends_on"]:
            edges.extend((dict(task_id=tid), spec["client_ref"]) for tid in target["after_task_ids"])
    return mappings
