"""Apply a signed-off packet in the current transaction. No dispatch or external permissions here."""

from base64 import b64encode
from datetime import timedelta

from . import budget, intakes, knowledge, presets, project_changes, proposals
from .core import GLOBAL, fail, parse, ref, require, stamp
from .kernel import authorize, dispatch, validate


def submit(tx, name, body, expected=None):
    validate("Command", dict(type=name, payload=body, expected_version=expected))
    authorize(tx, name, body)
    return dispatch(tx, name, body, expected)


def source(tx, draft, project, file):
    """Read bytes in transaction during graph validation; publish only on a real commit."""
    raw = file["text"].encode()
    mime = (
        "text/csv"
        if any(t["method"] in ("stats", "compare", "study") for t in draft["tasks"])
        else "text/plain"
    )
    artifact = tx.add(
        "artifacts",
        dict(
            project_id=project,
            run_id=None,
            mime=mime,
            size=len(raw),
            sha256=file["sha256"],
            available=True,
            stale=False,
            provenance=[],
        ),
        dict(source=file["name"], intake_reference=draft["reference"], expires_at=draft["valid_until"]),
    )
    tx.pending_inputs[artifact["id"]] = raw

    def publish():
        try:
            key = knowledge.stage_file(tx.files, dict(mime=mime, data_base64=b64encode(raw).decode()))
            require(key == file["sha256"], "EVIDENCE_MISMATCH")
        except (ValueError, OSError):
            fail("DEPENDENCY_UNAVAILABLE", "无法保存来源材料。")

    return ref(artifact), publish


def execution_profile(tx, draft, project, assigned):
    if "target" in draft and assigned:
        agent = project_changes.executor(tx, draft["target"])
        spec = tx.get("agent_specs", agent["data"]["current_spec_id"])["data"]["spec"]
        return assigned, agent["id"], spec["runtime_id"]
    caps = proposals.capabilities(tx)
    for kind, config, alias in proposals.CAPS:
        if not caps[kind]:
            caps[kind] = submit(
                tx,
                "capability.configure",
                dict(
                    alias=alias,
                    kind=kind,
                    config_ref=config,
                    enabled=True,
                    capability_id=None,
                    mode="simulated",
                ),
            )
    runtime = caps["runtime"]["id"]
    policy = caps["policy"]["id"]
    person = (
        tx.get("identities", assigned)
        if assigned
        else submit(
            tx,
            "identity.create",
            dict(
                name="本地执行 · " + draft["project_name"][:80],
                role="核对该项目的固定输入与计算结果",
                coordinator=False,
            ),
        )
    )
    spec = dict(
        name=person["data"]["name"],
        role="本地执行",
        objective=draft["goal"],
        kind="persistent",
        runtime_id=runtime,
        model_id=None,
        fallback_model_ids=[],
        skill_ids=[],
        tool_ids=[],
        context_scope_ids=[project],
        policy_id=policy,
        instructions="仅按已批准的方法处理项目固定输入。",
        ttl_seconds=None,
        limits=dict(
            max_iterations=1,
            max_attempts=1,
            max_concurrency=1,
            timeout_seconds=600,
            max_children=0,
            max_depth=0,
            can_spawn=False,
            max_nodes=len(draft["tasks"]),
            max_resume_segments=1,
            max_auto_seconds=3600,
        ),
    )
    actor = submit(tx, "agent.create", dict(project_id=project, spec=spec, allocations=[]))
    if "target" in draft:
        actor["meta"]["assigned_only"] = True
    agent = actor["id"]
    submit(
        tx,
        "participation.bind",
        dict(identity_id=person["id"], project_id=project, agent_id=agent),
        actor["version"],
    )
    for cap, actions in (
        (runtime, ["runtime.execute"]),
        (policy, ["context.read", "artifact.read", "artifact.upload"]),
    ):
        submit(
            tx,
            "grant.configure",
            dict(
                grant_id=None,
                action="grant",
                scope=dict(kind="project", id=project),
                actions=actions,
                capability_id=cap,
                principal_id=agent,
                expires_at=None,
            ),
        )
    return person["id"], agent, runtime


def allowance(tx, scope, limit, parent=None):
    return submit(
        tx,
        "budget.configure",
        dict(
            account_id=None,
            unit="calls",
            mode="simulated",
            limit_amount=limit,
            scope=scope,
            parent_id=parent,
        ),
    )


def worker_for(tx, draft, project, runtime, proposal, tasks):
    if "target" in draft:
        for w in tx.all("workers"):
            data = w["data"]
            if (
                w["meta"].get("commission")
                and data["enabled"]
                and data["trust_class"] == "business"
                and data["project_ids"] == [project]
                and data["runtime_ids"] == [runtime]
                and parse(data["expires_at"]) > tx.now
            ):
                if "task_ids" in w["meta"]:
                    tx.private(w)["meta"]["task_ids"].extend(tasks)
                return w
    worker = submit(
        tx,
        "worker.register",
        dict(
            name="本地执行 · " + draft["project_name"][:80],
            project_ids=[project],
            runtime_ids=[runtime],
            expires_at=stamp(tx.now + timedelta(days=14)),
        ),
    )
    worker["meta"]["commission"] = proposal["id"]
    if "target" in draft:
        worker["meta"]["task_ids"] = list(tasks)
    return worker


def apply(tx, row, proposal):
    require(not tx.system["meta"].get("recovery_id"), "SCOPE_DENIED")
    draft = proposal["meta"]["draft"]
    space, _, assigned, file = intakes.references(tx, draft, complete=True)
    target = draft.get("target")
    if target:
        project, mission, _ = project_changes.destination(tx, draft)
        project_changes.quiet(tx, project["id"])
    else:
        if not space:
            space = submit(tx, "space.create", dict(name=draft["space_name"]))
        mission = submit(
            tx,
            "mission.create",
            dict(
                space_id=space["id"],
                objective=draft["goal"],
                deadline=None,
                first_project={"name": draft["project_name"]},
                acceptance=draft["criteria"],
            ),
        )
        project = tx.get("projects", mission["data"]["first_project_id"])
    sid = space["id"]
    pid = project["id"]
    require(project["data"]["graph_revision"] == proposal["data"]["graph_revision"], "APPROVAL_STALE")
    roles = {}
    if "orchestration" in draft:
        from . import teamwork

        roles = teamwork.prepare(tx, proposal, pid, submit)
        first = roles[draft["tasks"][0]["key"]]
        identity, agent, runtime = first["identity_id"], first["agent_id"], first["runtime"]
    else:
        identity, agent, runtime = execution_profile(tx, draft, pid, assigned)
    project_changes.increase(tx, proposal["meta"].get("budget_changes", []), submit)
    limit = draft["limit"]
    global_account = budget._find(tx, GLOBAL, "calls") or allowance(
        tx, dict(kind="global", id=GLOBAL), limit
    )
    parent = budget._find(tx, mission["id"], "calls") or budget._find(tx, sid, "calls") or global_account
    local = budget._find(tx, pid, "calls") or allowance(
        tx, dict(kind="project", id=pid), limit, parent["id"]
    )
    tasks, edges, mappings = [], [], {}
    material, publish = source(tx, draft, pid, file) if file else (None, None)
    if any(t["method"] == "study" for t in draft["tasks"]):
        from .crew_tools import citation
        from .core import fingerprint

        text = citation(draft["orchestration"]["study"])
        reference, publish_table = source(
            tx,
            dict(draft, reference=None, tasks=[]),
            pid,
            dict(name="citation.json", text=text, sha256=fingerprint(text)),
        )
        data = tx.get("artifacts", material["id"])
        data["meta"]["citation"] = knowledge.evidence(tx, reference)
        publish_data = publish

        def publish():
            publish_table()
            publish_data()

    for t in draft["tasks"]:
        key = "task." + t["key"]
        role = roles.get(t["key"])
        fixed = material and t["method"] not in ("report", "synthesis", "inspect")
        tasks.append(
            presets.task(
                key,
                objective=t["objective"],
                criteria=[intakes.METHODS[t["method"]]],
                assigned_agent_id=role["agent_id"] if role else agent,
                model_override_id=role["model"] if role else None,
                required_tool_ids=[role["tool"]] if role else [],
                required_inputs=[material] if fixed else [],
                max_attempts=1 + draft["orchestration"]["retries"] if role else 1,
                deadline=draft["orchestration"]["until"] if role else None,
            )
        )
        edges.extend(("task." + dep, key) for dep in t["depends_on"])
        for check in t["covers"]:
            mappings.setdefault(check, []).append(key)
    if target:
        mappings = project_changes.graph_inputs(tx, draft, tasks, edges)
    tx.hook("before_commission_graph")
    graph = presets.revise(
        project,
        mission["data"]["criteria_version"],
        tasks,
        edges,
        mappings,
        reason="批准追加任务" if target else "批准委托方案",
    )
    submit(tx, "graph.revise", graph, project["version"])
    tx.hook("after_commission_graph")
    require(
        (target or not mission["data"]["unmapped_keys"])
        and project["data"]["graph_revision"] == proposal["data"]["graph_revision"] + 1,
        "INVALID_TRANSITION",
    )
    ids = [tx.id_map[t["client_ref"]] for t in tasks]
    if target and material:
        for task_id, item in zip(ids, draft["tasks"], strict=True):
            if item["method"] in ("stats", "report"):
                tx.get("tasks", task_id)["meta"]["commission_source"] = material
    worker = (
        tx.get("workers", first["worker_id"])
        if roles
        else worker_for(tx, draft, pid, runtime, proposal, ids)
    )
    intakes.change(tx, proposal, "applied")
    intakes.change(tx, row, "applied")
    row["data"].update(project_id=pid, space_id=sid)
    proposal["data"]["project_id"] = pid
    proposal["meta"]["decision_at"] = stamp(tx.now)
    tx.id_map.update(
        mission=mission["id"],
        identity=identity,
        agent=agent,
        worker=worker["id"],
        space=sid,
        budget=local["id"],
    )
    receipt = tx.add(
        "applications",
        dict(
            intake_id=row["id"],
            proposal_id=proposal["id"],
            number=proposal["data"]["number"],
            digest=proposal["data"]["digest"],
            space_id=sid,
            mission_id=mission["id"],
            project_id=pid,
            identity_id=identity,
            agent_id=agent,
            worker_id=worker["id"],
            graph_revision=project["data"]["graph_revision"],
            operation="append" if target else "create",
            budget_id=local["id"],
            task_ids=ids,
            trace_id=tx.trace_id,
            applied_at=stamp(tx.now),
        ),
    )
    if roles:
        teamwork.install(tx, receipt, proposal, roles, ids, submit)
    if publish:
        require(tx.publish_input is None, "INVALID_TRANSITION")
        tx.publish_input = publish
    tx.hook("commission_receipt")
    return receipt
