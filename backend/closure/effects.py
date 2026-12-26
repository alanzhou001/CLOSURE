"""M1 proposal, one-use dispatch, trusted settlement and independent reconciliation.

There is no HTTP operation for sending. The trusted local gateway first commits
a unique attempt, then contacts the independent simulated receiver at most once,
and only then reports the observation to Kernel. Admission never sends.
"""

from copy import deepcopy
from datetime import timedelta

from . import budget, decision, execution, knowledge
from .contract import validator
from .core import DomainError, Tx, digest, parse, require, stamp, uid
from .simulator import Receiver


def action_status(tx, task, intent_id=None):
    rows = [
        r
        for r in tx.all("effects")
        if r["meta"]["lineage_id"] == task["meta"]["lineage_id"]
        and (not intent_id or r["id"] == intent_id)
    ]
    require(len(rows) <= 200 and (not intent_id or len(rows) == 1), "INVALID_TRANSITION")
    return [deepcopy(r["data"]["status"]) for r in sorted(rows, key=lambda r: (r["created_at"], r["id"]))]


def _status(tx, effect, state, receipt=None):
    tx.touch(effect)["data"]["status"].update(state=state, receipt=deepcopy(receipt))


def _check_action(tx, run, action):
    from .recovery import guard_action

    guard_action(tx, run["meta"]["project_id"], action)
    require(action.get("mode") == "simulated", "FEATURE_DISABLED")
    require(validator("SimulatedAction").is_valid(action))
    d, m = run["data"], run["meta"]
    require(d["segment_kind"] != "dispatch", "SCOPE_DENIED")
    tool = decision.capability(tx, action["tool_id"], "tool")
    require(
        tool["data"]["revision"] == action["tool_revision"]
        and m["revisions"].get(tool["id"]) == action["tool_revision"],
        "APPROVAL_STALE",
    )
    require(
        tx.allowed(d["agent_id"], m["project_id"], "tool.invoke", tool["id"], d["task_id"]),
        "SCOPE_DENIED",
    )
    material = action["params"]["artifact_version"]
    artifact = tx.get("artifacts", material["id"])
    allowed = tx.get("snapshots", d["snapshot_id"])["data"]["input_evidence"]
    require(
        artifact["data"]["project_id"] == m["project_id"]
        and (material in allowed or artifact["data"]["run_id"] == run["id"]),
        "SCOPE_DENIED",
    )
    knowledge.raw_bytes(tx, material)


def _object(tx, effect, expires):
    meta = effect["meta"]
    run = tx.get("runs", meta["proposed_run_id"])
    action = meta["action"]
    _check_action(tx, run, action)
    decision.validate_binding(tx, run)
    task = tx.get("tasks", meta["task_id"])
    agent = tx.get("agents", meta["agent_id"])
    caps = [{"unit": "calls", "amount": 1}]
    accounts = budget.accounts(tx, meta["project_id"], agent, "calls", task)
    account_refs = [
        {"kind": "budget", "id": a["id"], "version": a["data"]["config_revision"]} for a in accounts
    ]
    authorization = [
        {
            "agent_id": a["id"],
            "epoch": a["meta"].get("auth_epoch", 0),
            "spec": a["data"]["current_spec_id"],
        }
        for a in budget._agents(tx, agent)
    ]
    binding = {
        "accounts": sorted(account_refs, key=lambda r: r["id"]),
        "runtime_id": run["data"]["runtime_id"],
        "revisions": run["meta"]["revisions"],
        "price": caps,
        "authorization": authorization,
        "target": action["target"],
        "mode": "simulated",
    }
    return {
        "schema_version": 1,
        "intent_id": effect["id"],
        "scope": effect["data"]["scope"],
        "purpose": task["data"]["objective"][:240],
        "action": deepcopy(action),
        "input_manifest": run["meta"]["binding"]["input_manifest_hash"],
        "budget_cap": caps,
        "risk": "requires_approval",
        "policy_version": run["meta"]["policy_version"],
        "expires_at": expires,
        "account_refs": [account_refs[-1]],
        "tool_binding_hash": digest(binding),
    }


def _request(tx, effect, predecessor=None):
    require(not tx.system["data"]["paused"], "PAUSED")
    require(
        not any(
            a["data"]["intent_id"] == effect["id"] and a["data"]["status"] in ("pending", "approved")
            for a in tx.all("approvals")
        ),
        "APPROVAL_STALE",
    )
    require(
        not any(
            a["state"] in ("dispatching", "unknown", "confirmed") for a in effect["data"]["attempts"]
        ),
        "EFFECT_UNKNOWN",
    )
    if predecessor:
        require(
            not any(
                a["meta"].get("reapproval_of_attempt_id") == predecessor for a in tx.all("approvals")
            ),
            "APPROVAL_STALE",
        )
    expires = stamp(tx.now + timedelta(seconds=tx.settings.approval_seconds))
    obj = _object(tx, effect, expires)
    row = tx.add(
        "approvals",
        {
            "intent_id": effect["id"],
            "mode": "simulated",
            "summary": "模拟复制至 " + obj["action"]["target"]["slot"],
            "object": obj,
            "action_digest": digest(obj),
            "status": "pending",
            "requested_by": effect["meta"]["agent_id"],
            "decided_by": None,
            "consumed_by": None,
        },
        {"project_id": effect["meta"]["project_id"], "reapproval_of_attempt_id": predecessor},
    )
    _status(tx, effect, "waiting_approval")
    effect["data"]["status"]["approval_id"] = row["id"]
    return row


def propose(tx: Tx, run, p):
    execution.match(tx, run, p)
    execution.check_continuation(tx, run, 2)
    action = p["action"]
    _check_action(tx, run, action)
    data = run["data"]
    task = tx.get("tasks", data["task_id"])
    lineage = task["meta"]["lineage_id"]
    # A second upload of the same bytes does not authorize another copy.
    # The approval digest still covers the exact artifact identity and version.
    fingerprint = digest(
        {
            "tool": tx.get("capabilities", action["tool_id"])["meta"]["config_ref"],
            "target": action["target"],
            "copies": action["params"]["copies"],
            "sha256": action["params"]["artifact_version"]["sha256"],
        }
    )
    meta = {
        "project_id": task["data"]["project_id"],
        "task_id": task["id"],
        "proposed_run_id": run["id"],
        "agent_id": data["agent_id"],
        "snapshot_id": data["snapshot_id"],
        "lineage_id": lineage,
        "fingerprint": fingerprint,
        "action": deepcopy(action),
    }
    effect = None
    for existing in tx.all("effects"):
        if existing["meta"]["lineage_id"] != lineage:
            continue
        status = existing["data"]["status"]
        require(status["state"] not in ("unknown", "dispatching"), "EFFECT_UNKNOWN")
        if status["slot"] == p["slot"] or existing["meta"]["fingerprint"] == fingerprint:
            require(
                existing["meta"]["fingerprint"] == fingerprint and status["slot"] == p["slot"],
                "APPROVAL_STALE",
            )
            # An unused, retired approval can only be re-proposed by an explicit successor.
            require(
                status["state"] in ("expired", "denied", "revoked")
                and task["data"]["supersedes_id"] == existing["meta"]["task_id"],
                "APPROVAL_STALE",
            )
            effect = existing
            tx.touch(effect)["meta"].update(meta)
    if effect is None:
        intent = uid()
        effect = tx.add(
            "effects",
            {
                "intent_id": intent,
                "scope": {"kind": "project", "id": task["data"]["project_id"]},
                "mode": "simulated",
                "attempts": [],
                "case_id": None,
                "status": {
                    "intent_id": intent,
                    "slot": p["slot"],
                    "approval_id": None,
                    "receipt": None,
                    "state": "proposed",
                },
            },
            meta,
            id=intent,
        )
    approval = _request(tx, effect)
    execution.point(tx, run, task, "dispatch", effect["id"])
    execution.yield_run(tx, run, "WAIT_APPROVAL")
    execution._block(tx, task, "WAIT_APPROVAL")
    return approval


def _verify_approval(tx, effect, row):
    d = row["data"]
    task = tx.get("tasks", effect["meta"]["task_id"])
    expiry = parse(d["object"]["expires_at"])
    end = min(expiry, decision._deadline(tx, task) or expiry)
    require(tx.now < end and effect["data"]["status"]["approval_id"] == row["id"], "APPROVAL_STALE")
    tx.guard(lambda: require(tx.now < end, "APPROVAL_STALE"))
    require(
        d["action_digest"]
        == digest(d["object"])
        == digest(_object(tx, effect, d["object"]["expires_at"])),
        "APPROVAL_STALE",
    )


def eligible(tx, effect):
    status = effect["data"]["status"]
    row = tx.get("approvals", status["approval_id"])
    require(status["state"] == "approved" and row["data"]["status"] == "approved", "APPROVAL_STALE")
    require(
        not any(
            a["state"] in ("dispatching", "unknown", "confirmed") for a in effect["data"]["attempts"]
        ),
        "EFFECT_UNKNOWN",
    )
    _verify_approval(tx, effect, row)
    return row


def _wake(tx, task):
    from . import goals

    if task["data"]["state"] != "blocked" or task["data"]["stale"] or tx.system["data"]["paused"]:
        return
    if task["data"]["blocked_reason"] not in {
        "WAIT_APPROVAL",
        "EFFECT_CONFIRMED",
        "EFFECT_UNKNOWN",
        "DISPATCH_INTERRUPTED",
        "EFFECT_NO_EFFECT",
    }:
        return
    tx.touch(task)["data"].update(state="pending", blocked_reason=None)
    goals.refresh(tx, task["data"]["project_id"])


def resume_waiting(tx, project_id=None):
    """A trusted report can arrive while paused. Only wake its own unconsumed point."""
    if tx.system["data"]["paused"]:
        return
    for task in tx.all("tasks"):
        if task["data"]["state"] != "blocked" or (
            project_id and task["data"]["project_id"] != project_id
        ):
            continue
        point_id = task["meta"].get("recovery_point_id")
        if not point_id or not tx.scope_active(task["data"]["project_id"]):
            continue
        point = tx.get("_points", point_id)["data"]
        if point["state"] != "available" or not point["intent_id"]:
            continue
        status = tx.get("effects", point["intent_id"])["data"]["status"]["state"]
        if (status, point["kind"]) in {("approved", "dispatch"), ("confirmed", "resume")}:
            _wake(tx, task)


def _retire(tx, approval, state):
    tx.touch(approval)["data"]["status"] = state
    effect = tx.get("effects", approval["data"]["intent_id"])
    _status(tx, effect, state)
    task = tx.get("tasks", effect["meta"]["task_id"])
    for run in tx.all("runs"):
        if run["data"]["dispatch_intent_id"] == effect["id"] and run["data"]["state"] in decision.ACTIVE:
            execution.stop(tx, run, "APPROVAL_STALE")
    if point_id := task["meta"].get("recovery_point_id"):
        saved = tx.get("_points", point_id)
        if saved["data"]["intent_id"] == effect["id"]:
            tx.touch(saved)["data"]["state"] = "cancelled"
    execution._block(tx, task, "APPROVAL_STALE")
    if task["data"]["blocked_reason"] == "WAIT_APPROVAL":
        tx.touch(task)["data"]["blocked_reason"] = "APPROVAL_STALE"


def command(tx, name, p, expected):
    require(tx.actor["role"] == "O", "SCOPE_DENIED")
    if name == "run.reconcile":
        return _reconcile(tx, p, expected)
    approval = tx.get("approvals", p["approval_id"])
    tx.check_version(approval, expected)
    d = approval["data"]
    effect = tx.get("effects", d["intent_id"])
    if name == "approval.revoke":
        require(d["status"] == "approved", "APPROVAL_STALE")
        _retire(tx, approval, "revoked")
        return approval
    require(
        name == "approval.resolve"
        and d["status"] == "pending"
        and p["action_digest"] == d["action_digest"],
        "APPROVAL_STALE",
    )
    _verify_approval(tx, effect, approval)
    tx.touch(approval)["data"]["decided_by"] = tx.actor["id"]
    if p["verdict"] == "approved":
        d["status"] = "approved"
        _status(tx, effect, "approved")
        _wake(tx, tx.get("tasks", effect["meta"]["task_id"]))
    else:
        _retire(tx, approval, "denied")
    return approval


def expire(tx):
    count = 0
    for approval in tx.all("approvals"):
        d = approval["data"]
        if d["status"] in ("pending", "approved") and parse(d["object"]["expires_at"]) <= tx.now:
            _retire(tx, approval, "expired")
            count += 1
    return count


def _grant(tx, run_id):
    require(tx.actor["role"] == "K", "SCOPE_DENIED")
    run = tx.get("runs", run_id)
    d = run["data"]
    require(d["segment_kind"] == "dispatch", "SCOPE_DENIED")
    execution.validate(tx, run)
    execution.check_continuation(tx, run, 1)
    effect = tx.get("effects", d["dispatch_intent_id"])
    approval = eligible(tx, effect)
    obj = approval["data"]["object"]
    require(
        run["meta"]["binding"]["cost_caps"] == obj["budget_cap"]
        and d["snapshot_id"] == effect["meta"]["snapshot_id"],
        "APPROVAL_STALE",
    )
    require(len(effect["data"]["attempts"]) < 200, "INVALID_TRANSITION")
    require(
        not any(
            r["data"]["unsettled"]
            for r in (
                tx.get("budgets", res["data"]["account_id"]) for res in budget.reservations(tx, run_id)
            )
        ),
        "BUDGET_EXCEEDED",
    )
    attempt_id = uid()
    charge = budget.begin(tx, run_id, "dispatch:" + attempt_id)
    attempt = tx.add(
        "_attempts",
        {
            "id": attempt_id,
            "version": 1,
            "intent_id": effect["id"],
            "approval_id": approval["id"],
            "run_id": run_id,
            "state": "dispatching",
            "provider_ref": None,
            "usage": [],
            "evidence": [],
        },
        {"charge_id": charge, "project_id": effect["meta"]["project_id"]},
        id=attempt_id,
    )
    tx.touch(approval)["data"].update(status="consumed", consumed_by=attempt_id)
    tx.event("approval.consumed", approval)
    _status(tx, effect, "dispatching")
    effect["data"]["attempts"].append(deepcopy(attempt["data"]))
    tx.private(run)["meta"]["attempt_id"] = attempt_id
    return attempt["data"], approval["data"]["action_digest"]


def _record_receipt(tx, attempt, item):
    key = item["id"]
    row = tx.find("_receipts", key)
    if not row:
        row = tx.add(
            "_receipts",
            {
                "project_id": attempt["meta"]["project_id"],
                "sha256": digest(item),
                "intent_id": item["intent_id"],
                "attempt_id": item["attempt_id"],
                "provider_ref": key,
                "payload": deepcopy(item),
            },
            id=key,
        )
    require(row["data"]["payload"] == item, "EVIDENCE_MISMATCH")
    return {"kind": "receipt", "id": key, "version": 1, "sha256": row["data"]["sha256"]}


def _case(tx, run, attempt):
    data = run["data"]
    if not data["case_id"]:
        case = tx.add(
            "reconciliations",
            {
                "run_id": run["id"],
                "items": [deepcopy(attempt["data"])],
                "unresolved": int(attempt["data"]["state"] == "unknown"),
            },
            {"project_id": run["meta"]["project_id"]},
        )
        tx.touch(run)["data"]["case_id"] = case["id"]
    return tx.get("reconciliations", data["case_id"])


def _update(tx, attempt, outcome, evidence, usage=None):
    d = attempt["data"]
    effect = tx.get("effects", d["intent_id"])
    require(d["state"] in ("unknown", "dispatching"), "INVALID_TRANSITION")
    tx.touch(attempt)
    d.update(
        state=outcome,
        version=attempt["version"],
        evidence=deepcopy(evidence),
        provider_ref=evidence[0]["id"] if evidence else None,
    )
    if usage is not None:
        d["usage"] = usage
    _status(tx, effect, outcome, evidence[0] if evidence else None)
    effect["data"]["attempts"] = [
        deepcopy(d) if a["id"] == d["id"] else a for a in effect["data"]["attempts"]
    ]
    return effect


def _business_point(tx, run, task, intent):
    if task["data"]["state"] != "blocked" or task["data"]["stale"]:
        return
    execution.point(tx, run, task, "confirmed", intent)
    _wake(tx, task)


def _settlement(tx, attempt, outcome, payload=None):
    require(tx.actor["role"] == "K", "SCOPE_DENIED")
    d = attempt["data"]
    run = tx.get("runs", d["run_id"])
    task = tx.get("tasks", run["data"]["task_id"])
    if d["state"] == "dispatching":
        try:
            execution.validate(tx, run)
        except DomainError:
            interrupt(tx, run)
    evidence = []
    if payload:
        obj = tx.get("approvals", d["approval_id"])["data"]
        require(
            payload["attempt_id"] == d["id"]
            and payload["intent_id"] == d["intent_id"]
            and payload["action_digest"] == obj["action_digest"]
            and payload["outcome"] == outcome,
            "EVIDENCE_MISMATCH",
        )
        evidence = [_record_receipt(tx, attempt, payload)]
    require(evidence or outcome == "unknown", "EVIDENCE_MISMATCH")
    actual = {"confirmed": 1, "no_effect": 0, "unknown": None}[outcome]
    usage = [{"unit": "calls", "amount": actual}]
    if d["state"] == outcome:
        require(evidence == d["evidence"], "EVIDENCE_MISMATCH")
        if outcome == "unknown" or d["usage"] == usage:
            return deepcopy(d)
        # The owner may already have resolved delivery without an invoice.
        # A late gateway invoice can then settle only the meter.
        budget.settle(tx, attempt["meta"]["charge_id"], actual)
        tx.touch(attempt)
        d.update(usage=usage, version=attempt["version"])
        effect = tx.get("effects", d["intent_id"])
        tx.touch(effect)["data"]["attempts"] = [
            deepcopy(d) if a["id"] == d["id"] else a for a in effect["data"]["attempts"]
        ]
        _sync_case(tx, run, d)
        return deepcopy(d)
    require(d["state"] in ("dispatching", "unknown"), "EFFECT_UNKNOWN")
    effect = _update(tx, attempt, outcome, evidence, usage)
    budget.settle(tx, attempt["meta"]["charge_id"], actual)
    state = {"confirmed": "yielded", "no_effect": "failed", "unknown": "unknown"}[outcome]
    if run["data"]["state"] == "running":
        execution.terminal(tx, run, state, outcome)
    execution._block(tx, task, "EFFECT_" + outcome.upper())
    if outcome == "confirmed":
        _business_point(tx, run, task, effect["id"])
    else:
        effect["data"]["case_id"] = _case(tx, run, attempt)["id"]
    _sync_case(tx, run, d)
    return deepcopy(d)


def _sync_case(tx, run, attempt_data):
    if case_id := run["data"]["case_id"]:
        case = tx.get("reconciliations", case_id)
        items = [
            deepcopy(attempt_data) if a["id"] == attempt_data["id"] else a for a in case["data"]["items"]
        ]
        tx.touch(case)["data"].update(items=items, unresolved=sum(a["state"] == "unknown" for a in items))


def report(tx, observation):
    """K-only delivery report, including late confirmations. Never allocate a second send."""
    require(tx.actor["role"] == "K", "SCOPE_DENIED")
    require(validator("EffectSettlement").is_valid(observation))
    attempt = tx.get("_attempts", observation["attempt_id"])
    require(attempt["data"]["intent_id"] == observation["intent_id"], "EVIDENCE_MISMATCH")
    outcome = observation["outcome"]
    amount = {"confirmed": 1, "no_effect": 0, "unknown": None}[outcome]
    require(observation["usage"] == [{"unit": "calls", "amount": amount}], "EVIDENCE_MISMATCH")
    payload = None
    if outcome != "unknown":
        require(len(observation["evidence"]) == 1, "EVIDENCE_MISMATCH")
        _proof(tx, attempt, observation, outcome)
        ident = observation["evidence"][0]["id"]
        require(ident == observation["provider_ref"], "EVIDENCE_MISMATCH")
        payload = tx.get("_receipts", ident)["data"]["payload"]
    else:
        require(not observation["evidence"] and observation["provider_ref"] is None, "EVIDENCE_MISMATCH")
    return _settlement(tx, attempt, outcome, payload)


def interrupt(tx, run):
    attempt_id = run["meta"].get("attempt_id")
    if not attempt_id:
        return False
    attempt = tx.get("_attempts", attempt_id)
    if attempt["data"]["state"] != "dispatching":
        return False
    # A stop or loss can only record uncertainty, never assert successful delivery.
    d = attempt["data"]
    task = tx.get("tasks", run["data"]["task_id"])
    effect = _update(tx, attempt, "unknown", [], [{"unit": "calls", "amount": None}])
    execution.terminal(tx, run, "unknown", "EFFECT_UNKNOWN")
    execution._block(tx, task, "EFFECT_UNKNOWN")
    effect["data"]["case_id"] = _case(tx, run, attempt)["id"]
    return d["state"] == "unknown"


def recover_before_send(tx, task, run):
    if run["meta"].get("attempt_id") or execution._has_unknown(tx, run):
        return
    effect = tx.get("effects", run["data"]["dispatch_intent_id"])
    try:
        eligible(tx, effect)
        execution.check_continuation(tx, run, 2)
    except DomainError:
        return
    execution.point(tx, run, task, "before_send", effect["id"])
    _wake(tx, task)


def _preflight(tx, ident):
    attempt = tx.get("_attempts", ident)["data"]
    require(attempt["state"] == "dispatching", "EFFECT_UNKNOWN")
    run = tx.get("runs", attempt["run_id"])
    execution.validate(tx, run)
    approval = tx.get("approvals", attempt["approval_id"])
    _verify_approval(tx, tx.get("effects", attempt["intent_id"]), approval)
    action = deepcopy(approval["data"]["object"]["action"])
    return action, knowledge.raw_bytes(tx, action["params"]["artifact_version"])


def dispatch(kernel, run_id, fault=None):
    """Trusted local gateway. The outbound operation is deliberately outside both transactions."""
    require(fault in (None, "lost_receipt", "crash_after_grant", "no_effect", "crash_after_receive"))
    attempt, hash_value = kernel.atomic(lambda tx: _grant(tx, run_id))
    if fault == "crash_after_grant":
        raise ConnectionError("Gateway interrupted after attempt commit")
    ident = attempt["id"]
    payload = None
    try:
        action, content = kernel.atomic(lambda tx: _preflight(tx, ident))
        require(action["target"]["namespace"] == "local-simulator", "FEATURE_DISABLED")
        if fault == "no_effect":
            payload = {
                "id": uid(),
                "intent_id": attempt["intent_id"],
                "attempt_id": ident,
                "action_digest": hash_value,
                "outcome": "no_effect",
            }
            outcome = "no_effect"
        else:
            receiver = Receiver(kernel.settings.receiver)
            receipt = receiver.receive(attempt["intent_id"], ident, hash_value, action, content)
            if fault == "crash_after_receive":
                raise ConnectionError("Gateway interrupted after delivery")
            outcome = "unknown" if fault == "lost_receipt" else "confirmed"
            if outcome == "confirmed":
                payload = next(
                    row for row in receiver.records(attempt["intent_id"]) if row["id"] == receipt["id"]
                )
    except (DomainError, OSError, ValueError, StopIteration):
        if fault == "crash_after_receive":
            raise
        outcome = "unknown"

    def commit_observation(tx):
        evidence = []
        if payload:
            if outcome == "no_effect":
                # Only this local simulator branch can attest it never called receive().
                evidence = [_record_receipt(tx, tx.get("_attempts", ident), payload)]
            else:
                evidence = [Receiver.evidence(payload)]
        return report(
            tx,
            {
                "intent_id": attempt["intent_id"],
                "attempt_id": ident,
                "outcome": outcome,
                "provider_ref": payload["id"] if payload else None,
                "evidence": evidence,
                "usage": [
                    {
                        "unit": "calls",
                        "amount": {"confirmed": 1, "no_effect": 0, "unknown": None}[outcome],
                    }
                ],
            },
        )

    return kernel.atomic(commit_observation)


def _proof(tx, attempt, item, target):
    d = attempt["data"]
    approval = tx.get("approvals", d["approval_id"])["data"]
    require(item["evidence"], "EVIDENCE_MISMATCH")
    for proof in item["evidence"]:
        require(proof["kind"] == "receipt", "EVIDENCE_MISMATCH")
        if target == "confirmed":
            receiver = Receiver(tx.settings.receiver)
            action = approval["object"]["action"]
            try:
                matching = [
                    payload
                    for payload in receiver.records(d["intent_id"])
                    if payload["attempt_id"] == d["id"]
                    and payload["action_digest"] == approval["action_digest"]
                    and payload.get("slot") == action["target"]["slot"]
                    and payload.get("sha256") == action["params"]["artifact_version"]["sha256"]
                    and receiver.evidence(payload) == proof
                ]
                receiver.copy_bytes(proof)
            except (ValueError, OSError):
                require(False, "EVIDENCE_MISMATCH")
            require(len(matching) == 1, "EVIDENCE_MISMATCH")
            _record_receipt(tx, attempt, matching[0])
        else:
            row = tx.find("_receipts", proof["id"])
            require(
                row
                and row["data"]["payload"]["outcome"] == "no_effect"
                and row["data"]["attempt_id"] == d["id"]
                and knowledge.check_evidence(tx, attempt["meta"]["project_id"], proof),
                "EVIDENCE_MISMATCH",
            )


def _reconcile(tx, p, expected):
    case = tx.get("reconciliations", p["case_id"])
    tx.check_version(case, expected)
    run = tx.get("runs", p["run_id"])
    require(case["data"]["run_id"] == run["id"] and run["data"]["case_id"] == case["id"], "INVALID_INPUT")
    task = tx.get("tasks", run["data"]["task_id"])
    ids = [item["attempt_id"] for item in p["items"]]
    retry = set(p["request_reapproval"])
    require(len(set(ids)) == len(ids) and retry <= set(ids), "INVALID_INPUT")
    require(not retry or not tx.system["data"]["paused"], "PAUSED")
    indexed = {a["id"]: a for a in case["data"]["items"]}
    for item in p["items"]:
        ident = item["attempt_id"]
        require(ident in indexed, "INVALID_INPUT")
        attempt = tx.get("_attempts", ident)
        d = attempt["data"]
        tx.check_version(attempt, item["expected_version"])
        require(d["intent_id"] == item["intent_id"] and d["run_id"] == run["id"], "INVALID_INPUT")
        target = {
            "effect_confirmed": "confirmed",
            "no_effect_confirmed": "no_effect",
            "unresolved": "unknown",
        }[item["outcome"]]
        require(d["state"] in ("unknown", target), "INVALID_TRANSITION")
        if target != "unknown":
            _proof(tx, attempt, item, target)
        effect = tx.get("effects", d["intent_id"])
        if target != d["state"]:
            _update(tx, attempt, target, item["evidence"])
            if target == "confirmed":
                _business_point(tx, run, task, effect["id"])
        if ident in retry:
            require(
                target == "no_effect"
                and task["data"]["state"] == "blocked"
                and not task["data"]["stale"],
                "APPROVAL_STALE",
            )
            execution.check_continuation(tx, run, 2)
            _request(tx, effect, ident)
            execution.point(tx, run, task, "reapproval", effect["id"])
            tx.touch(task)["data"]["blocked_reason"] = "WAIT_APPROVAL"
        indexed[ident] = deepcopy(d)
    case["meta"].setdefault("history", []).append(
        {"at": stamp(tx.now), "actor": tx.actor["id"], "items": deepcopy(p["items"])}
    )
    tx.touch(case)["data"].update(
        items=list(indexed.values()), unresolved=sum(a["state"] == "unknown" for a in indexed.values())
    )
    return case
