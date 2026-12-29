"""An owner directory is not a source of project credentials or implicit visibility."""

from . import decision, knowledge, organization
from .core import ref, require, stamp


def _revoked(tx, row):
    from .budget import _agents

    agent = tx.get("agents", row["data"]["agent_id"])
    tx.touch(row)["data"].update(state="revoked", revoked_at=stamp(tx.now))
    from . import mandates

    mandates.revoked(tx, row)
    organization.invalidate(tx, agent)
    # Fence active work before releasing control. Do not move data, change
    # unrelated grants, or convert an unresolved call into a new attempt.
    for run in tx.all("runs"):
        if run["data"]["state"] not in ("queued", "running"):
            continue
        principal = tx.get("agents", run["meta"]["principal_agent_id"])
        if any(agent["id"] in (a["id"], a["meta"].get("seat_id")) for a in _agents(tx, principal)):
            tx.touch(run)["data"]["stop_requested"] = True
    return row


def command(tx, name, p, version):
    if name in ("identity.create", "identity.revise"):
        existing = tx.get("identities", p["identity_id"]) if name == "identity.revise" else None
        if existing:
            tx.check_version(existing, version)
            require(not existing["meta"].get("temporary"), "SCOPE_DENIED")
        profile = {k: p[k] for k in ("name", "role", "coordinator")}
        if profile["coordinator"]:
            require(
                all(not a["data"]["coordinator"] or a == existing for a in tx.all("identities")),
                "STALE_VERSION",
                "已有总协调者，请先解除原席位。",
            )
        if existing:
            tx.touch(existing)["data"].update(profile)
            return existing
        return tx.add("identities", dict(**profile, primary_id=None, backup_id=None))
    if name == "space.contact":
        space = tx.get("spaces", p["space_id"])
        tx.check_version(space, version)
        require(space["data"]["state"] == "active", "INVALID_TRANSITION")
        if p["identity_id"]:
            require(not tx.get("identities", p["identity_id"])["meta"].get("temporary"), "SCOPE_DENIED")
        tx.touch(space)["data"]["contact_id"] = p["identity_id"]
        return space
    if name == "participation.revoke":
        row = tx.get("participations", p["participation_id"])
        tx.check_version(row, version)
        require(row["data"]["state"] == "active", "INVALID_TRANSITION")
        return _revoked(tx, row)
    require(name == "participation.bind")
    person = tx.get("identities", p["identity_id"])
    agent = tx.get("agents", p["agent_id"])
    if temporary := person["meta"].get("temporary"):
        require(
            tx.get(
                "capabilities",
                tx.get("agent_specs", agent["data"]["current_spec_id"])["data"]["spec"]["runtime_id"],
            )["meta"].get("commission")
            == temporary,
            "SCOPE_DENIED",
        )
    tx.check_version(agent, version)
    require(tx.project(agent) == p["project_id"] and not agent["data"]["parent_id"], "SCOPE_DENIED")
    organization.active(tx, p["project_id"])
    require(agent["data"]["state"] != "archived", "INVALID_TRANSITION")
    require(not tx.find("participations", agent["id"]), "STALE_VERSION")
    require(
        not any(
            row["data"]["identity_id"] == p["identity_id"]
            and row["data"]["project_id"] == p["project_id"]
            and row["data"]["state"] == "active"
            for row in tx.all("participations")
        ),
        "STALE_VERSION",
    )
    tx.touch(agent)
    return tx.add("participations", dict(**p, state="active", revoked_at=None), id=agent["id"])


def materials(tx, identity_id, project_id):
    """List only accepted local references authorized for this exact participant."""
    require(tx.settings.m4, "FEATURE_DISABLED")
    require(tx.actor["role"] == "O", "SCOPE_DENIED")
    link = next(
        (
            r["data"]
            for r in tx.all("participations")
            if r["data"]["identity_id"] == identity_id
            and r["data"]["project_id"] == project_id
            and r["data"]["state"] == "active"
        ),
        None,
    )
    require(link, "SCOPE_DENIED")
    agent = link["agent_id"]
    decision._authorized_agent(tx, tx.get("agents", agent))
    knowledge._access(tx, None, agent, project_id, [{"kind": "knowledge_version"}])
    versions = []
    for row in tx.all("knowledge"):
        d = row["data"]
        if d["project_id"] == project_id and d["visibility"] == "project" and d["head_accepted_id"]:
            version = ref(tx.get("knowledge_versions", d["head_accepted_id"]))
            knowledge.binding(tx, project_id, version, agent_id=agent, guard=True)
            versions.append(version)
    return dict(identity_id=identity_id, agent_id=agent, project_id=project_id, versions=versions)
