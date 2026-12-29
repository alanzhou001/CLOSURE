from copy import deepcopy
from datetime import timedelta

from .contract import STATES
from .core import GLOBAL, fail, parse, ref, require, stamp, uid

REGISTRY = {
    "runtime": {"deterministic.csv", "simulator.batch7", "fake.runtime", "deterministic.local"},
    "tool": {"simulator.copy"},
    "model": {"fake.model", "fake.fallback"},
    "policy": {"deterministic.review", "human.review"},
    "permission": {"local.permissions"},
    "skill": {"local.csv"},
}


def invalidate(tx, agent=None):
    tx.system["meta"]["auth_epoch"] += 1
    tx.private(tx.system)
    if agent:
        agent["meta"]["auth_epoch"] = agent["meta"].get("auth_epoch", 0) + 1
        tx.private(agent)
        for child in tx.all("agents"):
            if child["data"]["parent_id"] == agent["id"]:
                invalidate(tx, child)


def active(tx, project_id):
    require(tx.scope_active(project_id), "INVALID_TRANSITION")


def new_project(tx, mission, name, id=None):
    p = tx.add(
        "projects",
        dict(
            mission_id=mission["id"],
            name=name,
            state="active",
            graph_revision=0,
            knowledge_epoch=0,
            no_progress_count=0,
            stop_reason=None,
        ),
        id=id,
    )
    tx.add(
        "graphs",
        dict(
            project_id=p["id"],
            revision=0,
            nodes=[],
            edges=[],
            mappings=[],
            criteria_version=mission["data"]["criteria_version"],
        ),
        id=p["id"],
    )
    return p


def configure(tx, p, v):
    from .gateway import REGISTRY as live

    registry = live if p["mode"] == "live" else REGISTRY
    require(p["config_ref"] in registry.get(p["kind"], set()), "FEATURE_DISABLED")
    i = p["capability_id"]
    require(
        not any(
            r["id"] != i
            and r["data"]["alias"] == p["alias"]
            and r["data"]["kind"] == p["kind"]
            and r["data"]["mode"] == p["mode"]
            for r in tx.all("capabilities")
        ),
        "STALE_VERSION",
    )
    row = tx.get("capabilities", i) if i else None
    if row:
        tx.check_version(row, v)
        require(row["data"]["kind"] == p["kind"] and row["data"]["mode"] == p["mode"])
        row["meta"].setdefault("history", []).append([row["data"], row["meta"]["config_ref"]])
        invalidate(tx)
    rev = row["data"]["revision"] + 1 if row else 1
    i = i or uid()
    probe = None
    if p["kind"] == "runtime" and p["mode"] == "simulated":
        probe = dict(
            runtime_id=i,
            model_ids=[
                r["id"]
                for r in tx.all("capabilities")
                if r["data"]["kind"] == "model"
                and r["data"]["enabled"]
                and r["data"]["mode"] == "simulated"
            ],
            structured_output=True,
            tool_calls=True,
            can_cancel=True,
            can_resume=True,
            usage_units=["calls"],
            available=p["enabled"],
            reason=None if p["enabled"] else "disabled",
            probed_at=stamp(tx.now),
            revision=rev,
        )
    data = dict(
        alias=p["alias"], kind=p["kind"], mode=p["mode"], revision=rev, enabled=p["enabled"], probe=probe
    )
    if row:
        row["data"] = data
        row["meta"]["config_ref"] = p["config_ref"]
        return tx.touch(row)
    return tx.add("capabilities", data, {"config_ref": p["config_ref"]}, id=i)


def grant(tx, p, v):
    r = tx.get("grants", p["grant_id"]) if p["grant_id"] else None
    if r:
        tx.check_version(r, v)
        require(not r["data"]["revoked_at"], "INVALID_TRANSITION")
        invalidate(tx, tx.get("agents", r["data"]["principal_id"]))
    if p["action"] == "revoke":
        r["data"]["revoked_at"] = stamp(tx.now)
        return tx.touch(r)
    a = tx.get("agents", p["principal_id"])
    require(tx.participating(a["id"]), "SCOPE_DENIED")
    project = a["data"]["home_project_id"]
    scope = p["scope"]
    match = {
        ("global", GLOBAL),
        ("agent", a["id"]),
        *((ref(x)["kind"], x["id"]) for x in tx.ancestors(project)),
    }
    if scope["kind"] == "task":
        require(tx.project(tx.get("tasks", scope["id"])) == project, "SCOPE_DENIED")
    else:
        require((scope["kind"], scope["id"]) in match, "SCOPE_DENIED")
    require(not p["expires_at"] or parse(p["expires_at"]) > tx.now)
    cap = tx.get("capabilities", p["capability_id"])
    require(cap["data"]["enabled"], "SCOPE_DENIED")
    kind = cap["data"]["kind"]
    for action in p["actions"]:
        need = {"runtime.execute": "runtime", "tool.invoke": "tool", "model.invoke": "model"}.get(action)
        require(kind == need if need else kind in {"policy", "permission", "runtime"}, "SCOPE_DENIED")
        if a["data"]["parent_id"]:
            require(
                tx.allowed(
                    a["data"]["parent_id"],
                    project,
                    action,
                    cap["id"],
                    scope["id"] if scope["kind"] == "task" else None,
                ),
                "SCOPE_DENIED",
            )
    match_fields = ("principal_id", "scope", "capability_id")
    if r:
        require(all(r["data"][f] == p[f] for f in match_fields), "INVALID_INPUT")
    for old in tx.all("grants"):
        d = old["data"]
        if old != r and not d["revoked_at"] and all(d[f] == p[f] for f in match_fields):
            require(d["expires_at"] and parse(d["expires_at"]) <= tx.now, "STALE_VERSION")
            tx.touch(old)["data"]["revoked_at"] = stamp(tx.now)
    data = {k: p[k] for k in (*match_fields, "expires_at", "actions")}
    data.update(revoked_at=None, policy_version=tx.system["meta"]["policy_version"])
    if r:
        r["data"] = data
        return tx.touch(r)
    return tx.add("grants", data, {"project_id": project})


def valid_spec(tx, s, project):
    mode = tx.get("capabilities", s["runtime_id"])["data"]["mode"]
    if mode == "managed":
        require(
            tx.settings.m4
            and getattr(tx, "composing", None)
            == tx.get("capabilities", s["runtime_id"])["meta"]["commission"],
            "SCOPE_DENIED",
        )
    if mode == "live":
        from .gateway import enabled

        require(
            enabled(tx)
            and s["model_id"]
            and not s["tool_ids"]
            and not s["skill_ids"]
            and not s["limits"]["can_spawn"],
            "SCOPE_DENIED",
        )
    for kind, keys in [
        ("runtime", [s["runtime_id"]]),
        ("policy", [s["policy_id"]]),
        ("model", ([s["model_id"]] if s["model_id"] else []) + s["fallback_model_ids"]),
        ("skill", s["skill_ids"]),
        ("tool", s["tool_ids"]),
    ]:
        require(len(keys) == len(set(keys)))
        for key in keys:
            c = tx.get("capabilities", key)["data"]
            require(
                c["kind"] == kind
                and c["mode"] == ("simulated" if kind == "policy" else mode)
                and c["enabled"],
                "SCOPE_DENIED",
            )
    require(
        set(s["context_scope_ids"]) <= {x["id"] for x in tx.ancestors(project)} | {GLOBAL}, "SCOPE_DENIED"
    )
    require(s["ttl_seconds"] is None or s["ttl_seconds"] <= 31536000)


def agent(tx, p, v, *, managed_parent=None):
    s = p["spec"]
    existing = tx.get("agents", p["agent_id"]) if "agent_id" in p else None
    project = existing["data"]["home_project_id"] if existing else p["project_id"]
    active(tx, project)
    valid_spec(tx, s, project)
    if existing:
        tx.check_version(existing, v)
        require(existing["data"]["state"] != "archived", "INVALID_TRANSITION")
    pid = (
        existing["data"]["parent_id"]
        if existing
        else (tx.actor["id"] if tx.actor["role"] == "R" else None)
    )
    if managed_parent is not None:
        # The internal caller has just rechecked the live, signed tool choice.
        # Never accept a parent id from an owner or a model payload.
        require(
            not pid and not existing and tx.actor["role"] == "K"
            and getattr(tx, "composing", None)
            and managed_parent["meta"].get("commission") == tx.composing,
            "SCOPE_DENIED",
        )
        pid = managed_parent["id"]
    parent = tx.get("agents", pid) if pid else None
    agents = tx.all("agents")
    living = [r for r in agents if r["data"]["state"] != "archived"]
    depth = 0
    if parent:
        from .decision import _authorized_agent

        _authorized_agent(tx, parent)
        pd = parent["data"]
        limits = s["limits"]
        ps = tx.get("agent_specs", pd["current_spec_id"])["data"]["spec"]
        depth = pd["depth"] + 1
        require(pd["home_project_id"] == project and pd["state"] == "ready", "SCOPE_DENIED")
        require(ps["limits"]["can_spawn"] and depth <= min(2, ps["limits"]["max_depth"]), "SPAWN_LIMIT")
        if not existing:
            require(
                sum(a["data"]["parent_id"] == pid for a in living) < min(2, ps["limits"]["max_children"]),
                "SPAWN_LIMIT",
            )
        for k in ("skill_ids", "tool_ids", "context_scope_ids"):
            require(set(s[k]) <= set(ps[k]), "SCOPE_DENIED")
        require(
            s["runtime_id"] == ps["runtime_id"]
            and s["policy_id"] == ps["policy_id"]
            and {s["model_id"], *s["fallback_model_ids"]} <= {ps["model_id"], *ps["fallback_model_ids"]},
            "SCOPE_DENIED",
        )
        require(all(n <= ps["limits"][k] for k, n in limits.items()), "SCOPE_DENIED")
    if not existing:
        require(
            len(living) < 12 and sum(r["data"]["home_project_id"] == project for r in agents) < 10,
            "SPAWN_LIMIT",
        )
        require(pid or not p["allocations"], "SCOPE_DENIED")
    i = existing["id"] if existing else uid()
    rev = 1
    if existing:
        prior = tx.get("agent_specs", existing["data"]["current_spec_id"])["data"]
        require(prior["spec"]["kind"] == s["kind"] and prior["spec"]["ttl_seconds"] == s["ttl_seconds"])
        rev = prior["revision"] + 1
    spec = tx.add(
        "agent_specs", dict(agent_id=i, spec=deepcopy(s), revision=rev), {"project_id": project}
    )
    if existing:
        existing["data"].update(name=s["name"], current_spec_id=spec["id"])
        return tx.touch(existing)
    deadline = stamp(tx.now + timedelta(seconds=s["ttl_seconds"])) if s["ttl_seconds"] else None
    if parent and parent["data"]["expires_at"]:
        require(deadline and parse(deadline) <= parse(parent["data"]["expires_at"]), "SCOPE_DENIED")
    data = dict(
        name=s["name"],
        state="provisioning",
        parent_id=pid,
        root_id=parent["data"]["root_id"] if pid else i,
        depth=depth,
        current_spec_id=spec["id"],
        home_project_id=project,
        expires_at=deadline,
        busy=False,
    )
    row = tx.add("agents", data, dict(auth_epoch=0, allocations=p["allocations"]), id=i)
    if parent:
        from . import budget

        budget.allocate(tx, parent, row, p["allocations"])
        for g in tx.all("grants"):
            gd = g["data"]
            if (
                managed_parent is None
                and gd["principal_id"] == pid
                and not gd["revoked_at"]
                and gd["scope"]["kind"] in ("global", "space", "mission", "project")
            ):
                if gd["expires_at"] and parse(gd["expires_at"]) <= tx.now:
                    continue
                copy = deepcopy(gd)
                copy["principal_id"] = i
                copy["expires_at"] = min(filter(None, [deadline, gd["expires_at"]]), default=None)
                tx.add("grants", copy, dict(project_id=project, parent_grant_id=g["id"]))
    runtime = tx.get("capabilities", s["runtime_id"])
    if runtime["data"]["probe"] and runtime["data"]["probe"]["available"]:
        data["state"] = "ready"
    return row


def set_state(tx, p, v):
    k, i = p["resource"]["kind"], p["resource"]["id"]
    row = tx.get(k + "s", i)
    tx.check_version(row, v)
    d = row["data"]
    state = p["state"]
    machine = "AgentState" if k == "agent" else "ScopeState"
    require(state in STATES[machine][d["state"]], "INVALID_TRANSITION")
    if k == "agent":
        require(
            state != "ready" or not d["expires_at"] or parse(d["expires_at"]) > tx.now,
            "INVALID_TRANSITION",
        )
    if state == "archived":
        child = {
            "space": ("missions", "space_id"),
            "mission": ("projects", "mission_id"),
            "project": ("teams", "project_id"),
        }.get(k)
        if child:
            require(
                not any(
                    r["data"][child[1]] == i and r["data"]["state"] != "archived"
                    for r in tx.all(child[0])
                ),
                "INVALID_TRANSITION",
            )
        if k in ("agent", "project"):
            require(
                not any(
                    a["data"]["state"] != "archived"
                    and a["data"]["parent_id" if k == "agent" else "home_project_id"] == i
                    for a in tx.all("agents")
                ),
                "INVALID_TRANSITION",
            )
            require(
                not any(
                    x["data"]["state"] in ("queued", "running")
                    and (
                        (x["data"]["agent_id"] == i or x["meta"].get("principal_agent_id") == i)
                        if k == "agent"
                        else tx.project(x) == i
                    )
                    for x in tx.all("runs")
                ),
                "INVALID_TRANSITION",
            )
        if k == "team":
            for member in d["members"]:
                if not member["left_at"]:
                    member["left_at"] = stamp(tx.now)
            d["steward_id"] = None
        if k == "agent":
            from . import budget

            budget.release(tx, row)
    d["state"] = state
    if k != "team" and state in ("paused", "archived"):
        # Stopping a scope must survive a rapid reopen before the next lease sweep.
        for run in tx.all("runs"):
            if run["data"]["state"] != "running":
                continue
            if k == "agent":
                from .budget import _agents

                principal = tx.get("agents", run["meta"]["principal_agent_id"])
                affected = any(a["id"] == i for a in _agents(tx, principal))
            else:
                affected = any(a["id"] == i for a in tx.ancestors(tx.project(run)))
            if affected:
                tx.touch(run)["data"]["stop_requested"] = True
    return tx.touch(row)


def command(tx, name, p, v):
    if name == "capability.configure":
        return configure(tx, p, v)
    if name == "grant.configure":
        return grant(tx, p, v)
    if name == "system.pause":
        s = tx.system
        if not p["paused"]:
            from .recovery import guard_resume

            guard_resume(tx)
        if v is not None or not p["paused"]:
            tx.check_version(s, v)
        if s["data"]["paused"] != p["paused"]:
            from .decision import pause_clock

            pause_clock(tx, p["paused"])
            s["data"].update(paused=p["paused"], reason=p["reason"])
            if p["paused"]:
                s["data"]["execution_epoch"] += 1
            tx.touch(s)
        return s
    if name == "space.create":
        return tx.add("spaces", dict(name=p["name"], state="active", steward_id=None))
    if name.startswith("mission."):
        require(len(set(c["key"] for c in p["acceptance"])) == len(p["acceptance"]))
        if name == "mission.create":
            require(tx.get("spaces", p["space_id"])["data"]["state"] == "active", "INVALID_TRANSITION")
            first = uid()
            row = tx.add(
                "missions",
                dict(
                    space_id=p["space_id"],
                    state="active",
                    first_project_id=first,
                    criteria_version=1,
                    objective=p["objective"],
                    acceptance=p["acceptance"],
                    deadline=p["deadline"],
                    obligations=[],
                    accepted_keys=[],
                    unmapped_keys=[c["key"] for c in p["acceptance"]],
                    complete=False,
                ),
            )
            tx.hook("before_first_project")
            new_project(tx, row, p["first_project"]["name"], first)
            tx.id_map["first_project"] = first
        else:
            from . import goals

            row = tx.get("missions", p["mission_id"])
            tx.check_version(row, v)
            old = row["data"]["acceptance"]
            revised = old != p["acceptance"] or row["data"]["objective"] != p["objective"]
            row["meta"].setdefault("history", []).append(deepcopy(row["data"]))
            row["data"].update(
                objective=p["objective"],
                acceptance=p["acceptance"],
                deadline=p["deadline"],
                criteria_version=row["data"]["criteria_version"] + int(revised),
            )
            tx.touch(row)
            if revised:
                goals.revise_mission(tx, row, old)
        return row
    if name == "project.create":
        m = tx.get("missions", p["mission_id"])
        require(
            m["data"]["state"] == "active"
            and tx.get("spaces", m["data"]["space_id"])["data"]["state"] == "active",
            "INVALID_TRANSITION",
        )
        return new_project(tx, m, p["name"])
    if name == "project.revise":
        row = tx.get("projects", p["project_id"])
        tx.check_version(row, v)
        row["data"]["name"] = p["name"]
        return tx.touch(row)
    if name == "entity.state":
        return set_state(tx, p, v)
    if name == "team.create":
        active(tx, p["project_id"])
        return tx.add("teams", dict(**p, state="active", members=[], steward_id=None))
    if name in ("scope.steward", "team.member"):
        row = (
            tx.get(p["kind"] + "s", p["scope_id"])
            if name == "scope.steward"
            else tx.get("teams", p["team_id"])
        )
        tx.check_version(row, v)
        d = row["data"]
        require(d["state"] == "active", "INVALID_TRANSITION")
        aid = p["agent_id"]
        if aid:
            a = tx.get("agents", aid)
            require(a["data"]["state"] != "archived", "INVALID_TRANSITION")
            project = tx.project(a)
            require(
                (row["kind"] == "teams" and project == d["project_id"])
                or (row["kind"] == "spaces" and tx.ancestors(project)[0]["id"] == row["id"]),
                "SCOPE_DENIED",
            )
        member = next(
            (x for x in d.get("members", []) if x["agent_id"] == aid and not x["left_at"]), None
        )
        if name == "scope.steward":
            require(not aid or row["kind"] == "spaces" or member, "SCOPE_DENIED")
            d["steward_id"] = aid
        elif p["action"] == "add":
            require(not member, "INVALID_TRANSITION")
            d["members"].append(dict(agent_id=aid, role=p["role"], joined_at=stamp(tx.now), left_at=None))
        else:
            require(member, "NOT_FOUND")
            member["left_at"] = stamp(tx.now)
            if d["steward_id"] == aid:
                d["steward_id"] = None
            invalidate(tx)
        return tx.touch(row)
    if name.startswith("agent."):
        return agent(tx, p, v)
    if name == "worker.register":
        require(parse(p["expires_at"]) > tx.now)
        for i in p["project_ids"]:
            active(tx, i)
        for i in p["runtime_ids"]:
            cap = tx.get("capabilities", i)
            require(cap["data"]["enabled"] and cap["data"]["kind"] == "runtime")
        return tx.add(
            "workers",
            dict(**p, last_seen=None, enabled=True, trust_class="business"),
            dict(credential_epoch=1),
        )
    if name == "worker.revoke":
        w = tx.get("workers", p["worker_id"])
        tx.check_version(w, v)
        w["data"]["enabled"] = False
        w["meta"]["credential_epoch"] += 1
        invalidate(tx)
        for run in tx.all("runs"):
            if run["data"]["worker_id"] == w["id"] and run["data"]["state"] == "running":
                from .execution import stop

                stop(tx, run, "WORKER_REVOKED")
        return tx.touch(w)
    if name == "message.send":
        project = p["project_id"]
        active(tx, project)
        if p["recipient_id"]:
            require(tx.project(tx.get("agents", p["recipient_id"])) == project, "SCOPE_DENIED")
        if p["reply_to"]:
            prior = tx.get("messages", p["reply_to"])["data"]
            require(
                prior["project_id"] == project
                and (
                    tx.actor["role"] == "O"
                    or not prior["recipient_id"]
                    or tx.actor["id"] in (prior["sender_id"], prior["recipient_id"])
                ),
                "SCOPE_DENIED",
            )
        for link in p["refs"]:
            kind = {
                "knowledge_item": "knowledge",
                "capability": "capabilities",
                "spec": "agent_specs",
            }.get(link["kind"], link["kind"] + "s")
            target = tx.get(kind, link["id"])
            require(
                tx.project(target) == project
                and ref(target) == link
                and kind in ("tasks", "teams", "agents", "artifacts", "knowledge_versions"),
                "SCOPE_DENIED",
            )
            if kind in ("artifacts", "knowledge_versions"):
                from .knowledge import binding

                binding(tx, project, link, agent_id=tx.actor["id"])
        return tx.add(
            "messages",
            dict(**p, sender_id=tx.actor["id"], created_at=stamp(tx.now)),
            dict(commit_seq=tx.seq + 1),
        )
    fail("FEATURE_DISABLED")
