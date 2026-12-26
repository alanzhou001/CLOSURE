"""Small deterministic local example, constructed exclusively through commands."""

from datetime import timedelta

from .core import GLOBAL, stamp


def task(name="A", **overrides):
    return (
        dict(
            client_ref=name,
            objective=name,
            criteria=["artifact.nonempty"],
            priority=50,
            deadline=None,
            max_attempts=2,
            iteration=0,
            supersedes_id=None,
            assigned_agent_id=None,
            model_override_id=None,
            required_inputs=[],
            required_tool_ids=[],
            new_input_confirmed=False,
        )
        | overrides
    )


def provision(submit, now, limit=1000, collaborate=False):
    def create(n, **p):
        return submit(n, p)["resource"]["id"]

    runtime = create(
        "capability.configure",
        alias="det_csv",
        kind="runtime",
        config_ref="deterministic.csv",
        enabled=True,
        capability_id=None,
        mode="simulated",
    )
    policy = create(
        "capability.configure",
        alias="det_review",
        kind="policy",
        config_ref="deterministic.review",
        enabled=True,
        capability_id=None,
        mode="simulated",
    )
    space = create("space.create", name="Research")
    accept = [dict(key="calculation", text="计算正确"), dict(key="traceability", text="报告可追溯")]
    out = submit(
        "mission.create",
        dict(
            space_id=space,
            objective="科研复现",
            deadline=None,
            first_project={"name": "复现 A → B"},
            acceptance=accept,
        ),
    )
    mission = out["resource"]["id"]
    project = out["id_map"]["first_project"]
    spec = dict(
        name="Analyst",
        role="analyst",
        objective="复现均值",
        kind="persistent",
        runtime_id=runtime,
        model_id=None,
        fallback_model_ids=[],
        skill_ids=[],
        tool_ids=[],
        context_scope_ids=[project],
        policy_id=policy,
        instructions="Only read the fixed inputs",
        ttl_seconds=None,
        limits=dict(
            max_iterations=3,
            max_attempts=2,
            max_concurrency=2,
            timeout_seconds=600,
            max_children=2,
            max_depth=2,
            can_spawn=collaborate,
            max_nodes=100,
            max_resume_segments=8,
            max_auto_seconds=3600,
        ),
    )
    agent = create("agent.create", project_id=project, spec=spec, allocations=[])
    actions = ["context.read", "artifact.read", "artifact.upload", "knowledge.read"]
    if collaborate:
        actions += [
            "agent.create",
            "graph.revise",
            "task.delegate",
            "team.create",
            "team.member",
            "message.send",
            "message.read",
            "knowledge.propose",
        ]
    for capability, perms in [(runtime, ["runtime.execute"]), (policy, actions)]:
        create(
            "grant.configure",
            grant_id=None,
            action="grant",
            scope=dict(kind="project", id=project),
            actions=perms,
            capability_id=capability,
            principal_id=agent,
            expires_at=None,
        )
    account = create(
        "budget.configure",
        account_id=None,
        unit="calls",
        mode="simulated",
        limit_amount=limit,
        scope={"kind": "global", "id": GLOBAL},
        parent_id=None,
    )
    return dict(
        space=space,
        mission=mission,
        project=project,
        agent=agent,
        policy=policy,
        runtime=runtime,
        spec=spec,
        account=account,
    )


def register(submit, project, runtime, now, name="Local worker"):
    return submit(
        "worker.register",
        dict(
            name=name,
            project_ids=[project],
            runtime_ids=[runtime],
            expires_at=stamp(now + timedelta(days=14)),
        ),
    )["resource"]["id"]


def revise(project, criteria, tasks, edges=(), mappings=None, **changes):
    def node(name):
        return name if isinstance(name, dict) else {"client_ref": name}

    return (
        dict(
            project_id=project["id"],
            base_revision=project["data"]["graph_revision"],
            criteria_version=criteria,
            add_tasks=list(tasks),
            add_edges=[{"from": node(a), "to": node(b)} for a, b in edges],
            remove_edges=[],
            remove_task_ids=[],
            reason="Local reproducibility",
            mappings=[
                dict(criterion_key=k, targets=[node(x) for x in v]) for k, v in (mappings or {}).items()
            ],
        )
        | changes
    )
