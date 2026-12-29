"""Project-scoped accountability, deliberately separate from grants and execution."""

from .core import ref, require, stamp


def participant(tx, project_id, identity_id):
    return next(
        (
            p
            for p in tx.all("participations")
            if p["data"]["identity_id"] == identity_id
            and p["data"]["project_id"] == project_id
            and p["data"]["state"] == "active"
        ),
        None,
    )


def outstanding(tx, project_id):
    """Record a handoff manifest. No task, approval or unsettled effect changes owner."""
    from .goals import TERMINAL

    live = {
        "tasks": lambda d: d["state"] not in TERMINAL or d["stale"],
        "reviews": lambda d: d["status"] == "pending",
        "approvals": lambda d: d["status"] == "pending",
        "effects": lambda d: (
            d["status"]["state"] in ("dispatching", "unknown", "waiting_approval", "approved")
        ),
        "reservations": lambda d: d["state"] in ("reserved", "unsettled", "unknown"),
        "applications": lambda d: d.get("delivery_state") in ("executing", "submitted"),
        "proposals": lambda d: d["state"] == "pending",
    }
    return [
        ref(r)
        for kind, include in live.items()
        for r in tx.all(kind)
        if tx.project(r) == project_id and include(r["data"])
    ]


def transfer(tx, row, to):
    d = row["data"]
    if d["lead_id"] == to:
        return
    d["history"].append(
        dict(
            previous_id=d["lead_id"],
            next_id=to,
            at=stamp(tx.now),
            outstanding=outstanding(tx, d["project_id"]),
        )
    )
    tx.touch(row)["data"]["lead_id"] = to


def revoked(tx, seat):
    from . import goals

    d = seat["data"]
    # Grants are attached to one participation, not an identity that could
    # leave and rejoin. Retain the receipt but close its effective authority.
    for license in tx.all("licenses"):
        if license["meta"].get("seat") == seat["id"] and license["data"]["permission"] != "revoked":
            tx.touch(license)["data"].update(permission="revoked", at=stamp(tx.now))
    for share in tx.all("disclosures"):
        if share["meta"]["seat"] == seat["id"] and not share["data"]["revoked_at"]:
            tx.touch(share)["data"]["revoked_at"] = stamp(tx.now)
    if any(r["meta"]["seat"] == seat["id"] for r in tx.all("retrievals")):
        goals.refresh(tx, d["project_id"])
    row = tx.find("mandates", d["project_id"])
    if row and row["data"]["lead_id"] == d["identity_id"]:
        transfer(tx, row, None)


def install(tx, app):
    d, policy = app["data"], app["meta"]["policy"]
    if not {"summary", "weight", "hold", "spawn", "retrieval_id"}.intersection(policy):
        return
    pid = d["project_id"]
    # An append never silently edits a project-wide grant or hold.
    if d.get("operation") == "append" or tx.find("mandates", pid):
        return
    lead = tx.get("intakes", d["intake_id"])["data"].get("identity_id") or d["identity_id"]
    tx.add(
        "mandates",
        dict(
            project_id=pid,
            lead_id=lead,
            weight=policy.get("weight", 1),
            hold=policy.get("hold", False),
            summary=policy.get("summary", False),
            history=[],
            priority_at=None,
        ),
        id=pid,
    )


def command(tx, name, p, version):
    if name == "participation.reader":
        return reader(tx, p, version)
    if name == "participation.role":
        seat = tx.get("participations", p["participation_id"])
        tx.check_version(seat, version)
        require(seat["data"]["state"] == "active" and p["role"].strip(), "INVALID_TRANSITION")
        tx.touch(seat)["data"]["role"] = p["role"].strip()
        return seat
    require(name == "mandate.configure")
    pid = p["project_id"]
    require(tx.scope_active(pid), "INVALID_TRANSITION")
    row = tx.find("mandates", pid)
    if row:
        require(version is not None, "INVALID_INPUT")
        tx.check_version(row, version)
    else:
        require(version is None, "STALE_VERSION")
    if p["lead_id"] and (not row or row["data"]["lead_id"] != p["lead_id"]):
        require(
            participant(tx, pid, p["lead_id"]), "SCOPE_DENIED", "请从本项目仍在参与的成员中选择负责人。"
        )
    if not row:
        return tx.add("mandates", dict(**p, history=[], priority_at=None), id=pid)
    transfer(tx, row, p["lead_id"])
    tx.touch(row)["data"].update(p)
    if p["hold"]:
        row["data"]["priority_at"] = None
        row["meta"].pop("preferred", None)
    return row


def reader(tx, p, version):
    """Owner opt-in, local read capability. No model, runtime grant or worker."""
    from . import proposals
    from .commission import submit

    pid = p["project_id"]
    tx.check_version(tx.get("projects", pid), version)
    who = tx.get("identities", p["identity_id"])
    require(not who["meta"].get("temporary") and tx.scope_active(pid), "SCOPE_DENIED")
    require(
        not participant(tx, pid, who["id"]), "STALE_VERSION", "已有参与身份，请检查该身份的项目权限。"
    )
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
    policy = caps["policy"]["id"]
    spec = dict(
        name=who["data"]["name"][:60] + " · 阅读",
        role="资料核查",
        objective="按已授权用途读取固定资料",
        kind="persistent",
        runtime_id=caps["runtime"]["id"],
        model_id=None,
        policy_id=policy,
        context_scope_ids=[pid],
        fallback_model_ids=[],
        skill_ids=[],
        tool_ids=[],
        instructions="仅可读取本项目获准的资料。",
        ttl_seconds=None,
        limits=dict(
            max_iterations=1,
            max_attempts=1,
            max_concurrency=1,
            timeout_seconds=600,
            max_children=0,
            max_depth=0,
            can_spawn=False,
            max_nodes=1,
            max_resume_segments=1,
            max_auto_seconds=600,
        ),
    )
    agent = submit(tx, "agent.create", dict(project_id=pid, spec=spec, allocations=[]))
    seat = submit(tx, "participation.bind", dict(**p, agent_id=agent["id"]), agent["version"])
    submit(
        tx,
        "grant.configure",
        dict(
            grant_id=None,
            action="grant",
            scope=dict(kind="project", id=pid),
            actions=["context.read", "knowledge.read", "artifact.read"],
            capability_id=policy,
            principal_id=agent["id"],
            expires_at=None,
        ),
    )
    seat["data"]["role"] = "资料核查"
    return seat
