"""Apply a signed-off packet in the current transaction. No dispatch or external permissions here."""

from base64 import b64encode
from datetime import timedelta

from . import budget, intakes, knowledge, presets, proposals
from .core import GLOBAL, fail, ref, require, stamp
from .kernel import authorize, dispatch, validate


def submit(tx, name, body, expected=None):
    validate("Command", dict(type=name, payload=body, expected_version=expected))
    authorize(tx, name, body)
    return dispatch(tx, name, body, expected)


def source(tx, draft, project, file):
    """Read bytes in transaction during graph validation; publish only on a real commit."""
    raw = file["text"].encode()
    mime = "text/csv" if any(t["method"] == "stats" for t in draft["tasks"]) else "text/plain"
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


def apply(tx, row, proposal):
    require(not tx.system["meta"].get("recovery_id"), "SCOPE_DENIED")
    draft = proposal["meta"]["draft"]
    space, _, assigned, file = intakes.references(tx, draft, complete=True)
    if not space:
        space = submit(tx, "space.create", dict(name=draft["space_name"]))
    sid = space["id"]
    mission = submit(
        tx,
        "mission.create",
        dict(
            space_id=sid,
            objective=draft["goal"],
            deadline=None,
            first_project={"name": draft["project_name"]},
            acceptance=draft["criteria"],
        ),
    )
    pid = mission["data"]["first_project_id"]
    project = tx.get("projects", pid)
    require(project["data"]["graph_revision"] == proposal["data"]["graph_revision"], "APPROVAL_STALE")
    identity, agent, runtime = execution_profile(tx, draft, pid, assigned)
    limit = draft["limit"]
    global_account = budget._find(tx, GLOBAL, "calls") or allowance(
        tx, dict(kind="global", id=GLOBAL), limit
    )
    parent = budget._find(tx, sid, "calls") or global_account
    local = allowance(tx, dict(kind="project", id=pid), limit, parent["id"])
    tasks, edges, mappings = [], [], {}
    material, publish = source(tx, draft, pid, file) if file else (None, None)
    for t in draft["tasks"]:
        key = "task." + t["key"]
        tasks.append(
            presets.task(
                key,
                objective=t["objective"],
                criteria=[intakes.METHODS[t["method"]]],
                assigned_agent_id=agent,
                required_inputs=[material] if material and t["method"] != "report" else [],
                max_attempts=1,
            )
        )
        edges.extend(("task." + dep, key) for dep in t["depends_on"])
        for check in t["covers"]:
            mappings.setdefault(check, []).append(key)
    tx.hook("before_commission_graph")
    graph = presets.revise(
        project, mission["data"]["criteria_version"], tasks, edges, mappings, reason="批准委托方案"
    )
    submit(tx, "graph.revise", graph, project["version"])
    tx.hook("after_commission_graph")
    require(
        not mission["data"]["unmapped_keys"] and project["data"]["graph_revision"] == 1,
        "INVALID_TRANSITION",
    )
    worker = submit(
        tx,
        "worker.register",
        dict(
            name="本地执行 · " + draft["project_name"][:80],
            project_ids=[pid],
            runtime_ids=[runtime],
            expires_at=stamp(tx.now + timedelta(days=14)),
        ),
    )
    worker["meta"]["commission"] = proposal["id"]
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
            graph_revision=1,
            budget_id=local["id"],
            task_ids=[tx.id_map[t["client_ref"]] for t in tasks],
            trace_id=tx.trace_id,
            applied_at=stamp(tx.now),
        ),
    )
    if publish:
        tx.guard(publish)
    tx.hook("commission_receipt")
    return receipt
