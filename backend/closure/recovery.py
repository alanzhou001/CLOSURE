"""Controlled recovery commands. No new public API or outbound adapter.

The original instance supplies a separately pinned final ledger while retired.
The independent local receiver supplies delivery proof. Neither by itself lifts
the quarantine. No action, Run, approval or original reservation is fabricated.
"""

import json
import os
from copy import deepcopy
from pathlib import Path

from . import backup
from .contract import validator
from .core import OWNER, digest, fail, parse, require, stamp, uid
from .simulator import Receiver

SOURCE = "local-simulator"
MISMATCH = "EVIDENCE_MISMATCH"


def _owner(tx):
    require(
        tx.actor["role"] == "O"
        and tx.actor["id"] == OWNER
        and tx.actor.get("_hash")
        and tx.session_id
        and tx.actor.get("instance_epoch") == tx.system["meta"]["instance_epoch"],
        "SCOPE_DENIED",
    )


def _paused(tx, *, preserve_dialogue=False):
    require(tx.system["data"]["paused"] and not tx.system["data"]["live_effects"], "PAUSED")
    require(not any(r["data"]["state"] in ("queued", "running") for r in tx.all("runs")), "CAPACITY_BUSY")
    require(not any(a["data"]["state"] == "dispatching" for a in tx.all("_attempts")), "EFFECT_UNKNOWN")
    require(
        not any(turn["data"]["state"] in ("queued", "running") for turn in tx.all("turns")),
        "CAPACITY_BUSY",
    )
    for call in tx.all("_m2_calls"):
        bill = call["data"]
        if bill["state"] == "confirmed":
            continue
        # An interrupted M4 read may enter a frozen copy with its maximum
        # charge intact. It never authorizes retirement, release or replay.
        work = bill.get("work_id")
        turn = tx.find("turns", work) if work else None
        require(
            preserve_dialogue
            and turn
            and bill["state"] == "unknown"
            and turn["data"]["state"] in ("unknown", "cancelled")
            and turn["meta"].get("call_id") == call["id"]
            and turn["data"]["connection_id"] == bill["connection_id"]
            and turn["data"]["request_digest"] == bill["payload_digest"]
            and turn["data"]["ceiling_micro_usd"] == bill["ceiling_micro_usd"]
            and turn["data"]["actual_micro_usd"] is bill["actual_micro_usd"] is None,
            "EFFECT_UNKNOWN",
        )


def _journal(tx):
    try:
        directory = tx.settings.receiver
        require(not directory.is_symlink(), MISMATCH)
        if not directory.exists():
            return []
        receiver = Receiver(directory)
        rows = receiver.records(None)
        require(len({r["id"] for r in rows}) == len(rows), MISMATCH)
        for record in rows:
            require(record["outcome"] == "confirmed" and record["slot"], MISMATCH)
            receiver.copy_bytes(receiver.evidence(record))
        return rows
    except (ValueError, TypeError, KeyError, OSError):
        fail(MISMATCH, "Independent receipt journal is incomplete or inconsistent")


def _index(tx, kind):
    return {r["id"]: digest(r["data"]) for r in tx.all(kind)}


def calendar(tx):
    return dict(
        schedules={
            r["id"]: dict(
                next_at=r["data"]["next_at"], revision=r["meta"]["revision"], enabled=r["data"]["enabled"]
            )
            for r in tx.all("schedules")
        },
        occurrences={r["id"]: r["data"] for r in tx.all("occurrences")},
        drafts=sorted(r["data"]["day"] for r in tx.all("_briefs")),
    )


def checkpoint(tx):
    _owner(tx)
    _paused(tx, preserve_dialogue=True)
    require(not tx.system["meta"].get("source_retired"), "FEATURE_DISABLED")
    records = _journal(tx)
    return {
        "source": SOURCE,
        "journal_count": len(records),
        "journal_digest": digest(records),
        "calendar": calendar(tx),
        "charges": _index(tx, "_charges"),
        "attempts": _index(tx, "_attempts"),
        "m2_calls": _index(tx, "_m2_calls"),
    }


def _charge(tx, row):
    data = row["data"]
    run = tx.get("runs", data["run_id"])
    accounts = []
    for reservation in tx.all("reservations"):
        if reservation["data"]["run_id"] != run["id"] or reservation["meta"]["unit"] != data["unit"]:
            continue
        account = tx.get("budgets", reservation["data"]["account_id"])
        accounts.append(
            {
                "id": account["id"],
                "config": reservation["meta"]["config_revision"],
                "allocation": reservation["meta"]["allocation_id"],
            }
        )
    require(accounts and len(accounts) == len({r["id"] for r in accounts}), MISMATCH)
    return {
        "id": row["id"],
        "scope_id": run["meta"]["project_id"],
        "accounts": accounts,
        "cap": data["cap"],
        "unit": data["unit"],
        "observed_at": data["time"],
        "actual": data["actual"] if data["state"] == "settled" else None,
    }


def _source_seal(tx, info, pin):
    _owner(tx)
    _paused(tx)
    m = tx.system["meta"]
    require(not m.get("source_retired"), "FEATURE_DISABLED")
    require(info["instance_epoch"] == m["instance_epoch"] and info["cursor"] <= tx.seq, MISMATCH)
    require(parse(info["created_at"]) <= tx.now, MISMATCH)
    baseline = info["recovery"]
    records = _journal(tx)
    count = baseline["journal_count"]
    require(digest(records[:count]) == baseline["journal_digest"], MISMATCH)
    # A pre-existing bill or attempt modified outside the backup cannot be
    # silently overwritten by a new gap entry. Preserve the freeze for review.
    gaps = []
    for name, kind in (("charges", "_charges"), ("attempts", "_attempts")):
        current = _index(tx, kind)
        if any(current.get(key) != value for key, value in baseline[name].items()):
            gaps.append("changed_prior_" + name)
    if _index(tx, "_m2_calls") != baseline["m2_calls"]:
        gaps.append("external_coverage_required")
    charges = [_charge(tx, c) for c in tx.all("_charges") if c["id"] not in baseline["charges"]]
    attempts = {r["id"]: r for r in tx.all("_attempts") if r["id"] not in baseline["attempts"]}
    reports = []
    for record in records[count:]:
        attempt = attempts.pop(record["attempt_id"], None)
        require(attempt, MISMATCH)
        data = attempt["data"]
        approval = tx.get("approvals", data["approval_id"])["data"]
        obj = approval["object"]
        action = obj["action"]
        require(
            data["state"] in ("confirmed", "unknown")
            and data["intent_id"] == record["intent_id"] == obj["intent_id"]
            and approval["consumed_by"] == data["id"]
            and digest(obj) == record["action_digest"] == approval["action_digest"]
            and action["mode"] == "simulated"
            and action["target"] == {"namespace": SOURCE, "slot": record["slot"]}
            and action["params"]["artifact_version"]["sha256"] == record["sha256"]
            and obj["budget_cap"] == [{"unit": "calls", "amount": 1}],
            MISMATCH,
        )
        reports.append(
            {
                "source": SOURCE,
                "provider_receipt_key": record["id"],
                "evidence": Receiver.evidence(record),
                "intent_id": data["intent_id"],
                "scope_id": attempt["meta"]["project_id"],
                "target_hash": digest(action["target"]),
                "charge_id": attempt["meta"]["charge_id"],
                "observed_at": attempt["created_at"],
                "action_digest": approval["action_digest"],
            }
        )
    if any(r["data"]["state"] != "no_effect" for r in attempts.values()):
        gaps.append("unverified_delivery")
    return {
        "source": SOURCE,
        "calendar": calendar(tx),
        "manifest_sha256": pin,
        "instance_epoch": m["instance_epoch"],
        "start_at": info["created_at"],
        "stopped_at": stamp(tx.now),
        "cursor": tx.seq,
        "journal_count": len(records),
        "journal_digest": digest(records),
        "reports": reports,
        "charges": charges,
        "gaps": gaps,
    }


def isolate_source(kernel, actor, checkpoint, manifest_sha256, seal_path):
    """Permanently retire this source. Only use after draining and explicit operator approval."""
    info = backup.verified_json(Path(checkpoint) / "manifest.json", manifest_sha256)
    require(info.get("format") == 2 and info.get("recovery") and info.get("app") == backup.APP, MISMATCH)
    path = Path(seal_path)
    require(not path.resolve().is_relative_to(Path(checkpoint).resolve()), "SCOPE_DENIED")
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as file:

            def retire(tx):
                seal = _source_seal(tx, info, manifest_sha256)
                file.write(json.dumps(seal, sort_keys=True).encode())
                file.flush()
                os.fsync(file.fileno())
                tx.touch(tx.system)["meta"]["source_retired"] = True
                tx.c.exec_driver_sql("UPDATE tokens SET revoked=true")
                tx.c.exec_driver_sql("DELETE FROM views")
                tx.event("system.changed", tx.system, "RECOVERY_SOURCE_RETIRED")
                return seal["stopped_at"]

            stopped = kernel.atomic(retire, actor)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return {"seal_sha256": backup.sha(path), "stopped_at": stopped}


def initialize(tx, info, pin):
    """Called inside the restore transaction, prior to the target becoming usable."""
    from . import effects, execution

    require(tx.actor["role"] == "K", "SCOPE_DENIED")
    _paused(tx, preserve_dialogue=True)
    meta = tx.system["meta"]
    require(meta["instance_epoch"] == info["instance_epoch"] and not meta.get("source_retired"), MISMATCH)
    baseline = info["recovery"].get("calendar")
    if baseline is not None or tx.system["data"]["phase"] == "M3":
        require(calendar(tx) == baseline, MISMATCH)
    for rule in tx.all("schedules"):
        tx.touch(rule)["meta"].update(
            restore_hold=True, reason="RECOVERY_HOLD", stopped_at=rule["data"]["next_at"]
        )
        rule["data"].update(enabled=False, next_at=None)
    prior = meta.get("recovery_id")
    if prior:
        require(tx.get("_recovery_freezes", prior)["data"]["released"], "PAUSED")
    freeze = tx.add(
        "_recovery_freezes",
        {
            "manifest_sha256": pin,
            "source_epoch": meta["instance_epoch"],
            "start_at": info["created_at"],
            "end_at": None,
            "baseline": info["recovery"],
            "cursor": info["cursor"],
            "seal": None,
            "released": [],
            "reports": [],
            "gaps": [],
            "scopes": [r["id"] for r in tx.all("projects")],
            "accounts": {r["id"]: r["data"]["frozen"] for r in tx.all("budgets")},
        },
    )
    meta.update(instance_epoch=uid(), recovery_id=freeze["id"], auth_epoch=meta.get("auth_epoch", 0) + 1)
    control = tx.touch(tx.system)["data"]
    control.update(
        paused=True,
        live_effects=False,
        execution_epoch=control["execution_epoch"] + 1,
        reason="Recovery quarantine",
    )
    for worker in tx.all("workers"):
        m = tx.touch(worker)["meta"]
        m.update(bound=False, credential_epoch=m["credential_epoch"] + 1)
        m.pop("pending_gateway", None)
        worker["data"]["trust_class"] = "business"
    for claim in tx.all("_claims"):
        if not claim["data"]["revoked_at"]:
            tx.touch(claim)["data"]["revoked_at"] = stamp(tx.now)
    for approval in tx.all("approvals"):
        if approval["data"]["status"] in ("approved", "pending"):
            effects._retire(
                tx, approval, "revoked" if approval["data"]["status"] == "approved" else "expired"
            )
    for point in tx.all("_points"):
        if point["data"]["state"] == "available":
            tx.touch(point)["data"]["state"] = "cancelled"
    for task in tx.all("tasks"):
        execution._block(tx, task, "RECOVERY_HOLD")
    for account in tx.all("budgets"):
        tx.touch(account)["data"]["frozen"] = True
    tx.event("system.changed", tx.system, "RECOVERY_QUARANTINE")


def _row(tx):
    ident = tx.system["meta"].get("recovery_id")
    return tx.get("_recovery_freezes", ident) if ident else None


def _session(tx):
    _owner(tx)
    row = _row(tx)
    require(row and not tx.system["data"]["live_effects"], "FEATURE_DISABLED")
    return row


def _changed(tx, row, operation, reason=None, scope_id=None):
    tx.touch(row)
    tx.touch(tx.system)
    tx.event("system.changed", tx.system, operation)
    tx.add(
        "_recovery_audit",
        {
            "restore_id": row["id"],
            "at": stamp(tx.now),
            "decision": operation,
            "reason": reason,
            "owner": tx.actor["id"],
            "scope_id": scope_id,
            "version": tx.system["version"],
        },
    )


def _items(tx, kind, row):
    return sorted(
        (r for r in tx.all(kind) if r["data"]["restore_id"] == row["id"]), key=lambda r: r["id"]
    )


def _status(tx):
    row = _session(tx)
    d = row["data"]
    return {
        "version": tx.system["version"],
        "restore_id": row["id"],
        "paused": tx.system["data"]["paused"],
        "calendar": d.get("calendar_comparison"),
        "freeze": {
            "start_at": d["start_at"],
            "end_at": d["end_at"],
            "gaps": d["gaps"],
            "released": d["released"],
            "scopes": d["scopes"],
            "compared": bool(d["seal"]),
            "covered": bool(d["seal"]) and not d["gaps"],
            "pending_receipts": [
                proof["evidence"]
                for proof in d["reports"]
                if not tx.find("_recovery_facts", proof["provider_receipt_key"])
            ],
        },
        "facts": [r["data"] for r in _items(tx, "_recovery_facts", row)],
        "charges": [r["data"] for r in _items(tx, "_recovery_charges", row)],
    }


def status(kernel, actor):
    return kernel.atomic(_status, actor)


def _can_post(tx, freeze, charge):
    """Keep a complete unposted bill if even one constraint cannot be matched at t0."""
    if charge["scope_id"] not in freeze["scopes"] or charge["unit"] != "calls":
        return False
    for path in charge["accounts"]:
        account = tx.find("budgets", path["id"])
        if not account:
            return False
        data = account["data"]
        if (
            data["config_revision"] != path["config"]
            or data["mode"] != "simulated"
            or data["unit"] != charge["unit"]
        ):
            return False
        if path["allocation"]:
            edge = tx.find("_allocations", path["allocation"])
            if not edge or edge["data"]["closed"]:
                return False
    return True


def _post(tx, bill, adjust=False):
    data = bill["data"]
    actual = data["actual"]
    held = (data["cap"] if actual is None else 0) - (data["cap"] if adjust else 0)
    spent = actual or 0
    for path in data["accounts"]:
        account = tx.get("budgets", path["id"])
        d = account["data"]
        require(
            d["mode"] == "simulated"
            and d["unit"] == data["unit"] == "calls"
            and d["config_revision"] == path["config"],
            MISMATCH,
        )
        d["reserved"] += held
        d["unsettled"] += held
        d["settled"] += spent
        if path["allocation"]:
            edge = tx.get("_allocations", path["allocation"])
            require(not edge["data"]["closed"], MISMATCH)
            unused = tx.touch(edge)["data"]
            old = unused["unused"]
            unused["unused"] = max(0, min(unused["cap"], old - held - spent))
            d["earmarked"] += unused["unused"] - old
        require(min(d["reserved"], d["unsettled"], d["earmarked"]) >= 0, MISMATCH)
        d["excess"] = max(0, d["reserved"] + d["settled"] + d["earmarked"] - d["limit_amount"])
        tx.touch(account)
        tx.add(
            "_entries",
            {
                "account_id": account["id"],
                "operation_key": "recovery:" + bill["id"] + (":actual" if adjust else ":import"),
                "unit": data["unit"],
                "charge_id": data["id"],
                "restore_id": data["restore_id"],
                "reservation_id": None,
                "reserved": held,
                "unsettled": held,
                "settled": spent,
            },
        )


def _check_journal(tx, row):
    d = row["data"]
    require(d["seal"], "EFFECT_UNKNOWN")
    records = _journal(tx)
    count = d["journal_count"]
    require(len(records) >= count and digest(records[:count]) == d["journal_digest"], MISMATCH)
    # A later local delivery is legitimate only if this instance consumed
    # the exact approval after the restored project was released.
    for receipt in records[count:]:
        attempt = tx.find("_attempts", receipt["attempt_id"])
        require(
            attempt
            and attempt["meta"]["project_id"] in d["released"]
            and attempt["id"] not in d["baseline"]["attempts"],
            MISMATCH,
        )
        data = attempt["data"]
        approval = tx.get("approvals", data["approval_id"])["data"]
        require(
            approval["consumed_by"] == attempt["id"]
            and data["intent_id"] == receipt["intent_id"]
            and approval["action_digest"] == receipt["action_digest"],
            MISMATCH,
        )
    baseline = d["baseline"]
    require(digest(records[: baseline["journal_count"]]) == baseline["journal_digest"], MISMATCH)
    return records[baseline["journal_count"] : count]


def compare(kernel, actor, seal_path, seal_sha256, expected):
    """Verify full source coverage and book each post-checkpoint call exactly once."""
    seal = backup.verified_json(seal_path, seal_sha256)

    def apply(tx):
        row = _session(tx)
        d = row["data"]
        if d["seal"] == seal_sha256:
            return _status(tx)
        tx.check_version(tx.system, expected)
        _paused(tx)
        require(
            not d["seal"]
            and seal.get("source") == SOURCE
            and seal.get("manifest_sha256") == d["manifest_sha256"]
            and seal.get("instance_epoch") == d["source_epoch"]
            and seal.get("start_at") == d["start_at"]
            and seal.get("cursor", -1) >= d["cursor"]
            and parse(d["start_at"]) <= parse(seal["stopped_at"]) <= tx.now,
            MISMATCH,
        )
        if baseline := d["baseline"].get("calendar"):
            final = seal.get("calendar")
            require(
                final
                and all(final["occurrences"].get(i) == o for i, o in baseline["occurrences"].items()),
                MISMATCH,
            )
            d["calendar_comparison"] = dict(
                snapshot=baseline["schedules"],
                stopped=final["schedules"],
                quarantined=[
                    v for i, v in final["occurrences"].items() if i not in baseline["occurrences"]
                ],
                draft_days=final["drafts"],
                automatic_replay=False,
            )
        d.update(
            seal=seal_sha256,
            end_at=seal["stopped_at"],
            journal_count=seal["journal_count"],
            journal_digest=seal["journal_digest"],
            reports=seal["reports"],
            gaps=seal["gaps"],
        )
        records = _check_journal(tx, row)
        require(len(records) == len(d["reports"]), MISMATCH)
        for charge in seal["charges"]:
            require(
                not tx.find("_charges", charge["id"])
                and not tx.find("_recovery_charges", charge["id"])
                and parse(d["start_at"]) <= parse(charge["observed_at"]) <= parse(d["end_at"])
                and charge["accounts"]
                and type(charge["cap"]) is int
                and charge["cap"] >= 0
                and (charge["actual"] is None or type(charge["actual"]) is int and charge["actual"] >= 0),
                MISMATCH,
            )
            posted = _can_post(tx, d, charge)
            bill = tx.add(
                "_recovery_charges", charge | {"restore_id": row["id"], "posted": posted}, id=charge["id"]
            )
            if posted:
                _post(tx, bill)
            elif "unmapped_accounts" not in d["gaps"]:
                d["gaps"].append("unmapped_accounts")
        for rec, report in zip(records, d["reports"], strict=True):
            bill = tx.get("_recovery_charges", report["charge_id"])["data"]
            require(
                report["evidence"] == Receiver.evidence(rec)
                and report["source"] == SOURCE
                and rec["id"] == report["provider_receipt_key"]
                and rec["intent_id"] == report["intent_id"]
                and rec["action_digest"] == report["action_digest"]
                and bill["scope_id"] == report["scope_id"]
                and report["target_hash"] == digest({"namespace": SOURCE, "slot": rec["slot"]})
                and bill["cap"] == 1
                and bill["actual"] in (None, 1),
                MISMATCH,
            )
        _changed(tx, row, "RECOVERY_INTERVAL_COMPARED")
        return _status(tx)

    return kernel.atomic(apply, actor)


def import_recovery_fact(kernel, actor, proof, expected):
    """Match an independent receipt to a certified delivery without reconstructing lost rows."""

    def apply(tx):
        row = _session(tx)
        require(validator("Evidence").is_valid(proof) and proof["kind"] == "receipt", MISMATCH)
        ident = proof["id"]
        old = tx.find("_recovery_facts", ident)
        if old:
            require(old["data"]["restore_id"] == row["id"] and old["data"]["evidence"] == proof, MISMATCH)
            return _status(tx)
        _paused(tx)
        tx.check_version(tx.system, expected)
        _check_journal(tx, row)
        report = next((x for x in row["data"]["reports"] if x["evidence"] == proof), None)
        require(report, MISMATCH)
        effect = tx.find("effects", report["intent_id"])
        if effect:
            approval = tx.get("approvals", effect["data"]["status"]["approval_id"])
            require(
                approval["data"]["action_digest"] == report["action_digest"]
                and effect["meta"]["project_id"] == report["scope_id"],
                MISMATCH,
            )
        fact = deepcopy(report)
        fact.update(
            restore_id=row["id"], matched_intent_id=effect and effect["id"], resolution="confirmed"
        )
        tx.add("_recovery_facts", fact, id=ident)
        _changed(tx, row, "RECOVERY_FACT_IMPORTED", scope_id=report["scope_id"])
        return _status(tx)

    return kernel.atomic(apply, actor)


def _reason(value):
    require(isinstance(value, str) and value.strip() and len(value) <= 1024, "INVALID_INPUT")


def settle_charge(kernel, actor, charge_id, proof, expected, reason):
    """The M1 receiver attests a single copy. No estimate is accepted for any other tariff."""

    def apply(tx):
        row = _session(tx)
        _reason(reason)
        require(validator("Evidence").is_valid(proof) and proof["kind"] == "receipt", MISMATCH)
        bill = tx.get("_recovery_charges", charge_id)
        data = bill["data"]
        fact = tx.get("_recovery_facts", proof["id"])["data"]
        require(
            data["posted"]
            and fact["restore_id"] == data["restore_id"] == row["id"]
            and fact["charge_id"] == charge_id
            and fact["evidence"] == proof
            and data["cap"] == 1
            and data["unit"] == "calls",
            MISMATCH,
        )
        if data["actual"] is not None:
            require(data["actual"] == 1, MISMATCH)
            return _status(tx)
        _paused(tx)
        tx.check_version(tx.system, expected)
        _check_journal(tx, row)
        tx.touch(bill)["data"].update(actual=1, evidence_id=proof["id"])
        _post(tx, bill, adjust=True)
        _changed(tx, row, "RECOVERY_BILL_VERIFIED", reason, data["scope_id"])
        return _status(tx)

    return kernel.atomic(apply, actor)


def _applicable(tx, scope, project_id):
    from .budget import _scope

    if scope["kind"] in ("global", "space", "mission"):
        return scope["id"] in _scope(tx, {"kind": "project", "id": project_id})
    if scope["kind"] == "project":
        return scope["id"] == project_id
    return project_id in _scope(tx, scope)


def release(kernel, actor, project_id, expected, reason):
    """Clear only the explicitly approved project. A subsequent owner resume is separate."""

    def apply(tx):
        row = _session(tx)
        _paused(tx)
        _reason(reason)
        tx.check_version(tx.system, expected)
        d = row["data"]
        require(
            project_id in d["scopes"] and project_id not in d["released"] and tx.scope_active(project_id),
            "SCOPE_DENIED",
        )
        _check_journal(tx, row)
        require(
            not d["gaps"]
            and not _status(tx)["freeze"]["pending_receipts"]
            and not any(a["data"]["state"] == "unknown" for a in tx.all("_attempts")),
            "EFFECT_UNKNOWN",
        )
        require(
            not any(
                b["data"]["actual"] is None or b["data"]["actual"] > b["data"]["cap"]
                for b in _items(tx, "_recovery_charges", row)
            ),
            "BUDGET_EXCEEDED",
        )
        for account_id, frozen in d["accounts"].items():
            account = tx.get("budgets", account_id)
            data = account["data"]
            require(not data["unsettled"] and not data["excess"], "BUDGET_EXCEEDED")
            if (
                not frozen
                and data["frozen"]
                and data["mode"] == "simulated"
                and _applicable(tx, data["scope"], project_id)
            ):
                tx.touch(account)["data"]["frozen"] = False
        d["released"].append(project_id)
        _changed(tx, row, "RECOVERY_PROJECT_RELEASED", reason, project_id)
        return _status(tx)

    return kernel.atomic(apply, actor)


def guard_resume(tx):
    if row := _row(tx):
        _owner(tx)
        require(row["data"]["released"] and not tx.system["data"]["live_effects"], "PAUSED")
        _check_journal(tx, row)


def guard_scope(tx, project_id):
    if row := _row(tx):
        require(
            project_id in row["data"]["released"] and not tx.system["data"]["live_effects"],
            "SCOPE_DENIED",
        )


def guard_action(tx, project_id, action):
    if _row(tx):
        guard_scope(tx, project_id)
        require(validator("SimulatedAction").is_valid(action))
        target = digest(action["target"])
        require(
            not any(fact["data"]["target_hash"] == target for fact in tx.all("_recovery_facts")),
            "EFFECT_UNKNOWN",
            "Previously confirmed target is reference only",
        )


def guard_budget(tx, scope):
    if row := _row(tx):
        require(
            any(_applicable(tx, scope, project) for project in row["data"]["released"]), "SCOPE_DENIED"
        )
