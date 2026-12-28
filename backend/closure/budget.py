"""Hierarchical spending limits and a ledger driven only by trusted metering.

A reservation is the total ceiling for a run on one account. A charge slices
that ceiling, without reserving the slice again. One charge ID links every
account on the path, including non-tree constraints such as a task limit.
"""

from .core import Tx, fail, require, stamp, uid


def available(data, protected=None):
    if data["frozen"]:
        return 0
    free = data["limit_amount"] - data["settled"] - data["reserved"] - data["earmarked"]
    if protected is None:
        return max(0, free)
    return max(0, min(protected, free + protected))


def _scope(tx, scope):
    kind, ident = scope["kind"], scope["id"]
    if kind == "global":
        require(ident == tx.system["data"]["global_scope_id"], "NOT_FOUND")
        return []
    row = tx.get(kind + "s", ident)
    if kind == "space":
        return [tx.system["data"]["global_scope_id"]]
    key = {
        "mission": "space_id",
        "project": "mission_id",
        "task": "project_id",
        "agent": "home_project_id",
    }[kind]
    parent = row["data"][key]
    parent_kind = {"mission": "space", "project": "mission", "task": "project", "agent": "project"}[kind]
    ancestors = _scope(tx, {"kind": parent_kind, "id": parent}) + [parent]
    if kind == "agent":
        agents = _agents(tx, row)
        ancestors += [a["id"] for a in agents[:-1]]
    return ancestors


def _agents(tx, agent):
    chain = [agent]
    while parent := chain[-1]["data"]["parent_id"]:
        require(parent not in [a["id"] for a in chain], "SCOPE_DENIED")
        chain.append(tx.get("agents", parent))
    return chain[::-1]


def _find(tx, scope_id, unit, mode="simulated"):
    return next(
        (
            r
            for r in tx.all("budgets")
            if r["data"]["scope"]["id"] == scope_id
            and r["data"]["mode"] == mode
            and r["data"]["unit"] == unit
        ),
        None,
    )


def _new(tx, scope, unit, limit, parent_id=None, mode="simulated", **meta):
    return tx.add(
        "budgets",
        {
            "scope": scope,
            "unit": unit,
            "mode": mode,
            "parent_id": parent_id,
            "limit_amount": limit,
            "settled": 0,
            "reserved": 0,
            "unsettled": 0,
            "excess": 0,
            "earmarked": 0,
            "frozen": False,
            "config_revision": 1,
        },
        meta,
    )


def command(tx: Tx, name, p, expected):
    require(tx.actor["role"] == "O", "SCOPE_DENIED")
    if name == "budget.reconcile":
        return _reconcile(tx, p, expected)
    require(name == "budget.configure")
    from .recovery import guard_budget

    guard_budget(tx, p["scope"])
    if p["mode"] == "live":
        from .gateway import enabled

        require(enabled(tx) and p["unit"] == "calls", "FEATURE_DISABLED")
    scope, unit = p["scope"], p["unit"]
    ancestors = _scope(tx, scope)
    if p["parent_id"]:
        parent = tx.get("budgets", p["parent_id"])["data"]
        require(
            parent["scope"]["id"] in ancestors and parent["mode"] == p["mode"] and parent["unit"] == unit,
            "SCOPE_DENIED",
        )
    if scope["kind"] == "agent":
        require(
            tx.get("agents", scope["id"])["data"]["parent_id"] is None,
            "SCOPE_DENIED",
            "Child allowances can only come from their parent",
        )
    if p["account_id"] is None:
        require(expected is None and not _find(tx, scope["id"], unit, p["mode"]), "STALE_VERSION")
        return _new(tx, scope, unit, p["limit_amount"], p["parent_id"], mode=p["mode"])
    account = tx.get("budgets", p["account_id"])
    tx.check_version(account, expected)
    data = account["data"]
    require(all(data[k] == p[k] for k in ("scope", "parent_id", "mode", "unit")), "INVALID_INPUT")
    require(
        p["limit_amount"] >= data["reserved"] + data["settled"] + data["earmarked"], "BUDGET_EXCEEDED"
    )
    data.update(
        limit_amount=p["limit_amount"],
        config_revision=data["config_revision"] + 1,
        frozen=False,
        excess=0,
    )
    return tx.touch(account)


def accounts(tx, project_id, agent, unit="calls", task=None, mode="simulated"):
    """Look up all applicable constraints. Order is root -> attribution leaf."""
    chain = _agents(tx, agent)
    scopes = _scope(tx, {"kind": "project", "id": project_id}) + [project_id]
    scopes.extend(a["id"] for a in chain)
    if task:
        scopes.append(task["id"])
    result = []
    for scope in dict.fromkeys(scopes):
        account = _find(tx, scope, unit, mode)
        if account:
            result.append(account)
    require(
        result and result[0]["data"]["scope"]["kind"] == "global",
        "BUDGET_EXCEEDED",
        f"No simulated global account for {unit}",
    )
    for a in chain[1:]:
        account = _find(tx, a["id"], unit, mode)
        require(
            account and account["meta"].get("allocated") and not account["meta"].get("closed"),
            "BUDGET_EXCEEDED",
            "Missing child allocation",
        )
    return result


def _path(tx, project_id, agent, task, unit, mode="simulated"):
    chain = {a["id"] for a in _agents(tx, agent)}
    result = []
    for account in accounts(tx, project_id, agent, unit, task, mode):
        allocations = [
            a
            for a in tx.all("_allocations")
            if a["data"]["account_id"] == account["id"]
            and a["data"]["child_id"] in chain
            and not a["data"]["closed"]
        ]
        require(len(allocations) <= 1, "INVALID_TRANSITION")
        result.append((account, allocations[0] if allocations else None))
    return result


def _units(allocations):
    amounts = {part["unit"]: part["amount"] for part in allocations}
    require(len(amounts) == len(allocations), "INVALID_INPUT")
    return amounts


def allocate(tx, parent, child, allocations):
    """Protect a root allocation on all shared accounts exactly once.

    A grandchild borrows protection already held by its parent at those
    levels. Only its direct parent's account needs a new earmark.
    """
    require(child["data"]["parent_id"] == parent["id"], "SCOPE_DENIED")
    project = child["data"]["home_project_id"]
    for unit, amount in _units(allocations).items():
        path = _path(tx, project, parent, None, unit)
        require(not _find(tx, child["id"], unit), "STALE_VERSION")
        for account, inherited in path:
            data = account["data"]
            require(
                available(data, inherited["data"]["unused"] if inherited else None) >= amount,
                "BUDGET_EXCEEDED",
            )
            if inherited:
                continue
            data["earmarked"] += amount
            tx.touch(account)
            tx.add(
                "_allocations",
                {
                    "account_id": account["id"],
                    "child_id": child["id"],
                    "cap": amount,
                    "unused": amount,
                    "closed": False,
                },
            )
        _new(tx, {"kind": "agent", "id": child["id"]}, unit, amount, path[-1][0]["id"], allocated=True)


def release(tx, child):
    for edge in tx.all("_allocations"):
        data = edge["data"]
        if not data["closed"] and data["child_id"] == child["id"]:
            account = tx.get("budgets", data["account_id"])
            account["data"]["earmarked"] -= data["unused"]
            tx.touch(account)
            data.update(unused=0, closed=True)
            tx.touch(edge)
    for row in tx.all("budgets"):
        if row["data"]["scope"]["id"] == child["id"] and row["meta"].get("allocated"):
            row["meta"]["closed"] = True
            tx.touch(row)


def delegate(tx, parent, child, child_task, allocations):
    require(child["data"]["parent_id"] == parent["id"], "SCOPE_DENIED")
    for unit, amount in _units(allocations).items():
        project = child_task["data"]["project_id"]
        path = _path(tx, project, child, child_task, unit)
        require(
            all(
                available(account["data"], link["data"]["unused"] if link else None) >= amount
                for account, link in path
            ),
            "BUDGET_EXCEEDED",
        )
        require(not _find(tx, child_task["id"], unit), "STALE_VERSION")
        _new(
            tx, {"kind": "task", "id": child_task["id"]}, unit, amount, path[-1][0]["id"], delegated=True
        )
    child_task["meta"]["delegated_units"] = list(_units(allocations))
    tx.private(child_task)


def check(tx, task, agent, caps, *, high_risk=False, mode="simulated"):
    result = {}
    for unit, amount in _units(caps).items():
        require(unit in task["meta"].get("delegated_units", [unit]), "BUDGET_EXCEEDED")
        path = _path(tx, task["data"]["project_id"], agent, task, unit, mode)
        for account, edge in path:
            data = account["data"]
            # Never start another outbound action while its account has unresolved charges.
            require(not high_risk or not data["unsettled"], "BUDGET_EXCEEDED")
            require(
                not data["frozen"]
                and available(data, edge["data"]["unused"] if edge else None) >= amount,
                "BUDGET_EXCEEDED",
            )
        result[unit] = path
    return result


def _entry(tx, reservation, operation, reserved=0, settled=0, unsettled=0, charge=None):
    meta = reservation["meta"]
    account = tx.get("budgets", reservation["data"]["account_id"])
    data = account["data"]
    for key, delta in (("reserved", reserved), ("settled", settled), ("unsettled", unsettled)):
        data[key] += delta
        require(data[key] >= 0, "INVALID_TRANSITION", "Budget underflow")
    if meta.get("allocation_id"):
        edge = tx.get("_allocations", meta["allocation_id"])
        if not edge["data"]["closed"]:
            old = edge["data"]["unused"]
            new = max(0, min(edge["data"]["cap"], old - reserved - settled))
            data["earmarked"] += new - old
            edge["data"]["unused"] = new
            tx.touch(edge)
    data["excess"] = max(0, data["reserved"] + data["settled"] + data["earmarked"] - data["limit_amount"])
    if data["excess"]:
        data["frozen"] = True
    tx.touch(account)
    tx.add(
        "_entries",
        {
            "account_id": account["id"],
            "reservation_id": reservation["id"],
            "operation_key": f"{reservation['id']}:{operation}",
            "unit": data["unit"],
            "charge_id": charge,
            "reserved": reserved,
            "settled": settled,
            "unsettled": unsettled,
        },
    )


def reserve(tx, task, agent, run, caps):
    paths = check(
        tx,
        task,
        agent,
        caps,
        high_risk=run["data"]["segment_kind"] == "dispatch",
        mode=run["meta"].get("budget_mode", run["meta"].get("mode", "simulated")),
    )
    for unit, amount in _units(caps).items():
        for account, edge in paths[unit]:
            row = tx.add(
                "reservations",
                {
                    "run_id": run["id"],
                    "account_id": account["id"],
                    "amount": amount,
                    "actual": None,
                    "state": "reserved",
                    "details": [],
                },
                {
                    "unit": unit,
                    "allocation_id": edge["id"] if edge else None,
                    "project_id": task["data"]["project_id"],
                    "closed": False,
                    "config_revision": account["data"]["config_revision"],
                },
            )
            _entry(tx, row, "reserve", reserved=amount)


def reservations(tx, run_id, unit=None):
    return [
        r
        for r in tx.all("reservations")
        if r["data"]["run_id"] == run_id and (unit is None or r["meta"]["unit"] == unit)
    ]


def validate_reservations(tx, run):
    task = tx.get("tasks", run["data"]["task_id"])
    agent = tx.get("agents", run["meta"]["principal_agent_id"])
    for unit in _units(run["meta"]["cost_caps"]):
        applicable = accounts(
            tx,
            run["meta"]["project_id"],
            agent,
            unit,
            task,
            run["meta"].get("budget_mode", run["meta"].get("mode", "simulated")),
        )
        held = reservations(tx, run["id"], unit)
        require(
            {row["id"] for row in applicable} == {r["data"]["account_id"] for r in held},
            "BUDGET_EXCEEDED",
        )
    for row in reservations(tx, run["id"]):
        account = tx.get("budgets", row["data"]["account_id"])["data"]
        require(
            not row["meta"]["closed"]
            and not account["frozen"]
            and account["config_revision"] == row["meta"]["config_revision"],
            "BUDGET_EXCEEDED",
        )


def begin(tx: Tx, run_id, call_key, cap=1, unit="calls"):
    """K-only, durable before invocation. The regular Worker cannot meter itself."""
    from . import execution

    require(tx.actor["role"] == "K", "SCOPE_DENIED")
    require(call_key and type(cap) is int and cap >= 0)
    run = tx.get("runs", run_id)
    from .recovery import guard_scope

    guard_scope(tx, run["meta"]["project_id"])
    for record in tx.all("_charges"):
        data = record["data"]
        if (data["run_id"], data["call_key"], data["unit"]) == (run_id, call_key, unit):
            require(data["cap"] == cap, "IDEMPOTENCY_CONFLICT")
            return record["id"]
    execution.validate(tx, run)
    validate_reservations(tx, run)
    rows = reservations(tx, run_id, unit)
    require(rows, "BUDGET_EXCEEDED")
    for row in rows:
        if run["meta"].get("mode") == "live":
            # A sibling can lose its invoice after both Runs have claimed their slots.
            account = tx.get("budgets", row["data"]["account_id"])
            require(not account["data"]["unsettled"], "BUDGET_EXCEEDED")
        details = row["data"]["details"]
        require(
            len(details) < 200 and sum(d["amount"] for d in details) + cap <= row["data"]["amount"],
            "BUDGET_EXCEEDED",
        )
    charge = tx.add(
        "_charges",
        {
            "run_id": run_id,
            "call_key": call_key,
            "unit": unit,
            "cap": cap,
            "actual": None,
            "state": "started",
            "time": stamp(tx.now),
        },
    )
    for row in rows:
        row["data"]["details"].append(
            {"id": uid(), "charge_id": charge["id"], "amount": cap, "actual": None, "state": "started"}
        )
        tx.touch(row)
    return charge["id"]


def _summarize(tx, row):
    d = row["data"]
    states = {detail["state"] for detail in d["details"]}
    if "unknown" in states:
        d.update(state="unknown", actual=None)
    elif "started" in states or not row["meta"]["closed"]:
        d.update(state="reserved", actual=None)
    else:
        total = sum(item["actual"] for item in d["details"])
        d.update(
            state="capped" if "capped" in states else "settled" if states else "released", actual=total
        )
    tx.touch(row)


def _apply(tx, record, actual, state, evidence=None):
    data = record["data"]
    prior, old = data["state"], data["actual"]
    if prior == state and old == actual:
        return
    if prior == "settled":
        if state == "unknown":
            return
        fail("STALE_VERSION", "A conflicting meter result requires investigation")
    require(
        prior in ("started", "unknown") or (prior == "capped" and state == "settled"), "STALE_VERSION"
    )
    cap = data["cap"]
    if state == "capped":
        require(actual == cap)
    require(actual is None or (type(actual) is int and actual >= 0))
    before_hold = cap if prior in ("started", "unknown") else 0
    after_hold = cap if state == "unknown" else 0
    for row in reservations(tx, data["run_id"], data["unit"]):
        [detail] = [d for d in row["data"]["details"] if d["charge_id"] == record["id"]]
        detail.update(actual=actual, state=state)
        _entry(
            tx,
            row,
            f"{record['id']}:{state}",
            reserved=after_hold - before_hold,
            settled=(actual or 0) - (old or 0),
            unsettled=after_hold - (cap if prior == "unknown" else 0),
            charge=record["id"],
        )
        if actual is not None and actual > cap:
            tx.get("budgets", row["data"]["account_id"])["data"]["frozen"] = True
        _summarize(tx, row)
    data.update(state=state, actual=actual)
    record["meta"].setdefault("history", []).append(
        {"state": state, "actual": actual, "evidence": evidence or [], "at": stamp(tx.now)}
    )
    tx.touch(record)
    if prior in ("unknown", "capped") and actual is not None:
        run = tx.get("runs", data["run_id"])
        if run["meta"].get("mode") == "live" and run["data"]["state"] not in ("running", "queued"):
            # Late invoices change the meter only. They cannot reopen a stopped segment.
            records = [r for r in tx.all("_charges") if r["data"]["run_id"] == run["id"]]
            tx.touch(run)["data"]["usage"] = _usage(records)


def settle(tx: Tx, charge_id, actual):
    require(tx.actor["role"] == "K", "SCOPE_DENIED")
    _apply(tx, tx.get("_charges", charge_id), actual, "unknown" if actual is None else "settled")


def close(tx, run):
    """Close a segment. Release only portions demonstrably never handed out."""
    records = [r for r in tx.all("_charges") if r["data"]["run_id"] == run["id"]]
    for record in records:
        if record["data"]["state"] == "started":
            _apply(tx, record, None, "unknown")
    for row in reservations(tx, run["id"]):
        if row["meta"]["closed"]:
            continue
        row["meta"]["closed"] = True
        unused = row["data"]["amount"] - sum(d["amount"] for d in row["data"]["details"])
        if unused:
            _entry(tx, row, "release", reserved=-unused)
        _summarize(tx, row)
    return _usage(records)


def _usage(records):
    usage = {}
    for r in records:
        d = r["data"]
        old = usage.get(d["unit"], 0)
        usage[d["unit"]] = None if old is None or d["actual"] is None else old + d["actual"]
    return [{"unit": key, "amount": value} for key, value in sorted(usage.items())]


def _reconcile(tx, p, expected):
    from . import knowledge

    row = tx.get("reservations", p["reservation_id"])
    tx.check_version(row, expected)
    require(row["meta"]["unit"] == p["unit"])
    line = next((d for d in row["data"]["details"] if d["id"] == p["detail_id"]), None)
    require(line, "NOT_FOUND")
    charge = tx.get("_charges", line["charge_id"])
    outcome = {"actual": "settled", "capped": "capped", "unresolved": "unknown"}[p["outcome"]]
    if outcome != "unknown":
        require(
            p["evidence"] and knowledge.check_evidence(tx, row["meta"]["project_id"], p["evidence"]),
            "EVIDENCE_MISMATCH",
        )
        for proof in p["evidence"]:
            if proof["kind"] == "receipt":
                receipt = tx.get("_receipts", proof["id"])
                attempt = tx.get("_attempts", receipt["data"]["attempt_id"])
                require(attempt["meta"]["charge_id"] == charge["id"], "EVIDENCE_MISMATCH")
    require(charge["data"]["state"] in ("unknown", "capped", "settled"), "INVALID_TRANSITION")
    require(outcome != "unknown" or charge["data"]["state"] == "unknown", "STALE_VERSION")
    _apply(tx, charge, p["amount"], outcome, p["evidence"])
    return row
