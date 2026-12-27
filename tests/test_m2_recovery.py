"""M2-03a, T19 recovery branch. No application service and no pre-existing database."""

import json
import os
import shutil
from contextlib import contextmanager
from pathlib import Path
from time import monotonic

import pytest
from closure import backup, decision, delivery, effects, execution, verification, views
from closure.core import DomainError, parse, stamp
from closure.db import connect, migrate
from closure.kernel import Kernel, Settings
from closure.presets import register
from closure.simulator import Receiver

from tests.private_pg import private_pg
from tests.support import task
from tests.test_domain_transactions import deliver, other_world
from tests.test_runtime_effects import approve, gateway_claim, prepare, propose
from tests.test_runtime_transactions import calls


@contextmanager
def database():
    with private_pg() as pg:
        engine = connect(pg.url)
        try:
            migrate(engine)
            yield engine
        finally:
            engine.dispose()


def owner(k):
    token = k.pair(k.pairing())
    return token, k.authenticate(token)


def pause(k, actor, paused=True):
    state = k.rows("system")[0]
    k.command(
        "system.pause",
        {"paused": paused, "reason": "isolated recovery exercise"},
        state["version"],
        actor=actor,
    )


def tickets(k, w):
    other = other_world(k, w)
    other.graph([task("control")])
    [run] = other.schedule()
    [claim] = [
        k.atomic(lambda tx: execution.claim(tx, {"runtime_ids": [other.runtime]}), other.w)["lease"]
    ]
    exchange = k.atomic(lambda tx: execution.exchange(tx, {"claim_id": claim["claim_id"]}), other.w)
    r = k.authenticate(exchange["run_token"])
    lease = k.atomic(lambda tx: execution.lease(tx, tx.get("runs", run["id"])), r)
    review = deliver(k, other, b"independent audit", "text/plain", (lease, r))
    evidence = k.atomic(lambda tx: verification.evidence_ticket(tx, review["id"]))
    assert k.authenticate(evidence)["role"] == "E"
    assert k.atomic(verification.autocheck) == 1
    unused = register(k.command, w.project, w.runtime, k.settings.clock())
    return (
        other,
        claim["claim_id"],
        unused,
        [
            w.worker_token,
            other.worker_token,
            exchange["run_token"],
            evidence,
            k.pairing(),
            k.pairing(unused),
        ],
    )


def save_results(branch, report):
    if root := os.environ.get("CLOSURE_EVIDENCE"):
        output = Path(root)
        output.mkdir(parents=True, exist_ok=True)
        path = output / ("m3-recovery.json" if report["test"].startswith("T21") else "m2-recovery.json")
        data = json.loads(path.read_text()) if path.exists() else {}
        data[branch] = report
        path.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n")


@pytest.mark.parametrize("existing", [False, True], ids=["absent-intent", "approved-at-backup"])
@pytest.mark.parametrize("m3", [False, True])
def test_t19_t21_receiver_survives_loss_of_the_business_database(tmp_path, existing, m3):
    from closure import recovery

    root = tmp_path
    receiver = Receiver(root / "receiver")
    with database() as primary:
        original = Kernel(primary, Settings(root / "original", receiver.directory))
        if m3:
            from closure import schedule

            original.atomic(schedule.activate)
        token, actor = owner(original)
        w, gateway, action = prepare(original)
        other, old_claim, unbound, old = tickets(original, w)
        old.append(token)
        limits = {}
        for project in (w.project, other.project):
            config = {
                "account_id": None,
                "scope": {"kind": "project", "id": project},
                "unit": "calls",
                "parent_id": None,
                "mode": "simulated",
                "limit_amount": 9,
            }
            account = original.command("budget.configure", config)["resource"]["id"]
            limits[project] = config | {"account_id": account}
        if existing:
            approval = propose(original, w, action)
            approve(original, approval)
        else:
            assert not original.rows("effects")
        with pytest.raises(DomainError):
            backup.save(original, actor, root / "not-paused", recovery=True)
        pause(original, actor)
        page = original.atomic(lambda tx: views.page(tx, {"limit": 2}), actor)
        assert page["next_cursor"]
        assert original.atomic(delivery.flush) > 0
        snapshot = backup.save(original, actor, root / "backup", recovery=True)
        manifest = backup.sha(snapshot / "manifest.json")
        info = json.loads((snapshot / "manifest.json").read_bytes())
        original_counts = {
            name: len(original.rows(name))
            for name in ("runs", "_charges", "effects", "approvals", "_attempts")
        }
        initial = calls(original)["settled"]
        assert info["counts"]["events"] == info["cursor"]
        assert info["delivery"]["consumed"] > 0
        pause(original, actor, False)
        if not existing:
            approval = propose(original, w, action)
            approve(original, approval)
        intent = approval["data"]["intent_id"]
        dispatch_id = gateway_claim(original, w, gateway)
        assert effects.dispatch(original, dispatch_id, "lost_receipt")["state"] == "unknown"
        [proof] = receiver.receipts(intent)
        assert receiver.copy_bytes(proof) == b"abc"
        assert calls(original)["unsettled"] == 1
        failed_at = monotonic()
        failure = stamp()
        pause(original, actor)
        seal = root / "seal.json"
        isolation = recovery.isolate_source(original, actor, snapshot, manifest, seal)
        with pytest.raises(DomainError):
            original.atomic(decision.schedule)
        with pytest.raises(DomainError):
            original.pairing()

    with database() as dest:
        damaged = root / "damaged"
        shutil.copytree(snapshot, damaged)
        (damaged / "files" / info["files"][0]).write_bytes(b"altered")
        with pytest.raises(DomainError):
            backup.restore(damaged, dest, root / "new", manifest_sha256=manifest)
        assert not (root / "new").exists()
        with pytest.raises(DomainError):
            backup.restore(snapshot, dest, root / "new", manifest_sha256="0" * 64)
        with dest.connect() as db:
            assert db.exec_driver_sql("select count(*) from resources").scalar_one() == 0
        backup.restore(snapshot, dest, root / "new", manifest_sha256=manifest)
        k = Kernel(dest, Settings(root / "new", receiver.directory))
        w.kernel = other.kernel = k
        [state] = k.rows("system")
        assert state["data"]["paused"] and not state["data"]["live_effects"]
        assert state["meta"]["instance_epoch"] != info["instance_epoch"]
        assert all(
            (root / "new" / key).read_bytes() == (snapshot / "files" / key).read_bytes()
            for key in info["files"]
        )
        assert calls(k)["frozen"]
        assert not k.atomic(decision.schedule)
        for stale in old:
            with pytest.raises(DomainError):
                k.authenticate(stale)
        with pytest.raises(DomainError):
            k.pair(old[-3])
        with pytest.raises(DomainError):
            k.pair(old[-2], unbound)
        with pytest.raises(DomainError):
            k.atomic(lambda tx: None, actor)
        _, fresh = owner(k)
        with pytest.raises(DomainError):
            k.atomic(
                lambda tx: views.page(
                    tx, {"limit": 2, "cursor": page["next_cursor"], "view_id": page["view_id"]}
                ),
                fresh,
            )
        worker = k.authenticate(k.bootstrap(other.worker))
        with pytest.raises(DomainError):
            k.atomic(lambda tx: execution.exchange(tx, {"claim_id": old_claim}), worker)
        if existing:
            assert k.row("approvals", approval["id"])["data"]["status"] in ("revoked", "expired")
            assert all(p["data"]["state"] != "available" for p in k.rows("_points"))
        else:
            assert not k.rows("effects")
        assert not k.atomic(lambda tx: delivery.consume(tx, k.events()[0]))
        with pytest.raises(DomainError):
            pause(k, fresh, False)
        with pytest.raises(DomainError):
            recovery.status(k, k.owner)
        s = recovery.status(k, fresh)
        with pytest.raises(DomainError):
            recovery.release(k, fresh, w.project, s["version"], "missing source coverage")
        with pytest.raises(DomainError):
            recovery.compare(k, fresh, seal, "0" * 64, s["version"])
        original_receiver = k.settings.receiver
        k.settings.receiver = root / "empty-receiver"
        with pytest.raises(DomainError, match="EVIDENCE_MISMATCH"):
            recovery.compare(k, fresh, seal, isolation["seal_sha256"], s["version"])
        k.settings.receiver = original_receiver
        assert not k.rows("_recovery_charges")
        before = s["version"]
        s = recovery.compare(k, fresh, seal, isolation["seal_sha256"], before)
        assert s == recovery.compare(k, fresh, seal, isolation["seal_sha256"], before)
        with pytest.raises(DomainError, match="EVIDENCE_MISMATCH"):
            recovery.import_recovery_fact(k, fresh, {}, s["version"])
        assert calls(k)["frozen"] and calls(k)["unsettled"] == 1
        held = calls(k)["unsettled"]
        with pytest.raises(DomainError):
            recovery.import_recovery_fact(k, fresh, proof | {"sha256": "0" * 64}, s["version"])
        with pytest.raises(DomainError):
            recovery.release(k, fresh, w.project, s["version"], "no independent proof")
        before = s["version"]
        s = recovery.import_recovery_fact(k, fresh, proof, before)
        assert s == recovery.import_recovery_fact(k, fresh, proof, before)
        assert len(s["facts"]) == 1 and bool(s["facts"][0]["matched_intent_id"]) == existing
        with pytest.raises(DomainError):
            recovery.import_recovery_fact(k, fresh, proof | {"sha256": "f" * 64}, s["version"])
        assert calls(k)["unsettled"] == 1
        with pytest.raises(DomainError):
            recovery.release(k, fresh, w.project, s["version"], "charge missing")
        [charge] = [c for c in s["charges"] if c["actual"] is None]
        before = s["version"]
        s = recovery.settle_charge(k, fresh, charge["id"], proof, before, "one verified local copy")
        assert s == recovery.settle_charge(
            k, fresh, charge["id"], proof, before, "one verified local copy"
        )
        actual_after = calls(k)["settled"]
        assert actual_after == initial + (1 if existing else 2)
        assert calls(k)["unsettled"] == calls(k)["reserved"] == 0
        assert calls(k)["frozen"]
        for name, count in original_counts.items():
            assert len(k.rows(name)) == count
        with pytest.raises(DomainError):
            recovery.release(k, fresh, w.project, before, "stale baseline")
        s = recovery.release(
            k, fresh, w.project, s["version"], "source retired, one copy and invoice verified"
        )
        assert not calls(k)["frozen"] and not w.schedule()
        allowed = k.row("budgets", limits[w.project]["account_id"])["data"]
        restricted = k.row("budgets", limits[other.project]["account_id"])
        assert not allowed["frozen"] and allowed["settled"] == 2 and restricted["data"]["frozen"]
        w.w = k.authenticate(k.bootstrap(w.worker))
        pause(k, fresh, False)
        ready = stamp()
        rto = monotonic() - failed_at
        rpo = (parse(isolation["stopped_at"]) - parse(info["created_at"])).total_seconds()
        assert rpo >= 0 and rto > 0
        with pytest.raises(DomainError, match="SCOPE_DENIED"):
            k.command(
                "budget.configure",
                limits[other.project] | {"limit_amount": 10},
                restricted["version"],
                actor=fresh,
            )
        for stale in old:
            with pytest.raises(DomainError):
                k.authenticate(stale)
        if existing:
            retired = k.row("approvals", approval["id"])
            with pytest.raises(DomainError, match="APPROVAL_STALE"):
                k.command(
                    "approval.resolve",
                    {
                        "approval_id": retired["id"],
                        "action_digest": retired["data"]["action_digest"],
                        "verdict": "approved",
                    },
                    retired["version"],
                    actor=fresh,
                )
        assert not w.schedule()
        other.graph([task("bypass")])
        assert not other.schedule()
        material = action["params"]["artifact_version"]
        spec = task(
            "new-key",
            required_inputs=[{i: material[i] for i in ("kind", "id", "version")}],
            required_tool_ids=[action["tool_id"]],
        )
        w.graph([spec])
        [new] = w.schedule()
        lease, actor = w.claim()
        with pytest.raises(DomainError) as denied:
            k.atomic(
                lambda tx: effects.propose(
                    tx,
                    tx.get("runs", new["id"]),
                    {
                        "run_id": new["id"],
                        "fence": lease["fence"],
                        "slot": "renamed",
                        "action": action,
                    },
                ),
                actor,
            )
        assert denied.value.code == "EFFECT_UNKNOWN"
        assert receiver.receipts(intent) == [proof] and len(receiver.records(None)) == 1
        assert not k.rows("_attempts")
        adjustments = [
            {key: row["data"][key] for key in ("unit", "reserved", "unsettled", "settled")}
            for row in k.rows("_entries")
            if row["data"].get("restore_id") == s["restore_id"]
        ]
        # The same calls constrain a project and a global account; they are not two physical calls.
        assert sum(e["settled"] for e in adjustments) == 2 * (actual_after - initial)
        assert sum(e["reserved"] for e in adjustments) == sum(e["unsettled"] for e in adjustments) == 0
        save_results(
            "approved_at_t0" if existing else "missing_at_t0",
            {
                "test": "T21 M3 recovery" if m3 else "T19 recovery only",
                "checkpoint": info["created_at"],
                "failure": failure,
                "isolated": isolation["stopped_at"],
                "ready": ready,
                "revision": info["app"],
                "migration": info["schema"],
                "manifest_sha256": manifest,
                "source_seal_sha256": isolation["seal_sha256"],
                "old_claim_denied": True,
                "old_view_denied": True,
                "approved_at_backup": existing,
                "remaining_project_freezes": len(s["freeze"]["scopes"]) - len(s["freeze"]["released"]),
                "executed_actions": len(receiver.records(None)),
                "excess": allowed["excess"],
                "project_charges": allowed["settled"],
                "global_before": initial,
                "global_reconciled": actual_after,
                "unknown_held": held,
                "account_adjustments": adjustments,
                "recovery_audit": [e["data"]["decision"] for e in k.rows("_recovery_audit")],
                "cursor": info["cursor"],
                "files_verified": len(info["files"]),
                "delivery": info["delivery"],
                "old_credentials_denied": len(old),
                "clock": "PostgreSQL UTC / monotonic",
                "rpo_seconds": rpo,
                "rto_seconds": rto,
                "rpo_target_seconds": 86400,
                "rto_target_seconds": 3600,
                "rpo_met": rpo <= 86400,
                "rto_met": rto <= 3600,
                "facts": len(s["facts"]),
                "simulated_deliveries": len(receiver.receipts(intent)),
                "fabricated_attempts": len(k.rows("_attempts")) - original_counts["_attempts"],
                "post_checkpoint_charges": len(s["charges"]),
                "outstanding": calls(k)["unsettled"],
                "scope_bypass_denied": True,
                "bad_file_denied": True,
                "receipt_conflict_denied": True,
                "cause_if_over_target": None
                if rpo <= 86400 and rto <= 3600
                else "isolated server setup or post-checkpoint activity",
            },
        )


@pytest.mark.parametrize("disposition", ["reserved", "unknown", "overrun", "confirmed"])
def test_t19_gateway_interval_must_be_resolved_and_covered(tmp_path, disposition):
    """Exercise internal admission and invented meter responses only. No transport is invoked."""
    from datetime import timedelta

    from closure import gateway, recovery

    rule = gateway.Permit(
        provider="mcp",
        account="offline",
        purpose="csv_read",
        fields=["edition"],
        operations=["probe"],
        expires=stamp(parse(stamp()) + timedelta(minutes=5)),
        max_calls=2,
        max_seconds=10,
        max_micro_usd=0,
    )
    receiver = tmp_path / "receiver"
    with database() as db:
        k = Kernel(db, Settings(tmp_path / "files", receiver, permits={"mcp": rule}))
        w, _, _ = prepare(k)
        k.atomic(gateway.activate)
        _, actor = owner(k)
        pause(k, actor)
        snap = backup.save(k, actor, tmp_path / "t0", recovery=True)
        pin = backup.sha(snap / "manifest.json")
        pause(k, actor, False)
        ident = k.atomic(lambda tx: gateway.reserve(tx, "mcp", "probe", {"edition": "v1"}, "offline"))
        if disposition != "reserved":
            reply = (
                None
                if disposition == "unknown"
                else gateway.Reply({}, actual_micro_usd=int(disposition == "overrun"))
            )
            assert k.atomic(lambda tx: gateway.settle(tx, ident, reply, 0.1)) == disposition
        pause(k, actor)
        path = tmp_path / "seal.json"
        if disposition != "confirmed":
            with pytest.raises(DomainError, match="EFFECT_UNKNOWN"):
                backup.save(k, actor, tmp_path / "invalid", recovery=True)
            with pytest.raises(DomainError, match="EFFECT_UNKNOWN"):
                recovery.isolate_source(k, actor, snap, pin, path)
            assert not path.exists() and not (tmp_path / "invalid").exists()
            assert k.atomic(lambda tx: tx.system["data"]["paused"], actor)
            return
        sealed = recovery.isolate_source(k, actor, snap, pin, path)
    with database() as db:
        backup.restore(snap, db, tmp_path / "new", manifest_sha256=pin)
        k = Kernel(db, Settings(tmp_path / "new", receiver, permits={"mcp": rule}))
        _, actor = owner(k)
        with pytest.raises(DomainError):
            k.atomic(gateway.activate)
        assert not k.atomic(gateway.enabled)
        state = recovery.status(k, actor)
        state = recovery.compare(k, actor, path, sealed["seal_sha256"], state["version"])
        assert "external_coverage_required" in state["freeze"]["gaps"]
        with pytest.raises(DomainError, match="EFFECT_UNKNOWN"):
            recovery.release(k, actor, w.project, state["version"], "no provider coverage")
        assert calls(k)["frozen"]


def test_t19_post_checkpoint_project_keeps_unmatched_facts_without_opening_any_account(tmp_path):
    """A new project and all of its accounts were created after the recoverable data point."""
    from closure import recovery

    receiver = Receiver(tmp_path / "independent")
    with database() as db:
        k = Kernel(db, Settings(tmp_path / "original", receiver.directory))
        _, actor = owner(k)
        pause(k, actor)
        snapshot = backup.save(k, actor, tmp_path / "backup", recovery=True)
        pin = backup.sha(snapshot / "manifest.json")
        pause(k, actor, False)
        w, gateway, action = prepare(k)
        approval = propose(k, w, action)
        approve(k, approval)
        run = gateway_claim(k, w, gateway)
        assert effects.dispatch(k, run, "lost_receipt")["state"] == "unknown"
        [proof] = receiver.receipts(approval["data"]["intent_id"])
        pause(k, actor)
        seal = tmp_path / "seal.json"
        result = recovery.isolate_source(k, actor, snapshot, pin, seal)
    with database() as db:
        backup.restore(snapshot, db, tmp_path / "new", manifest_sha256=pin)
        k = Kernel(db, Settings(tmp_path / "new", receiver.directory))
        _, actor = owner(k)
        s = recovery.status(k, actor)
        s = recovery.compare(k, actor, seal, result["seal_sha256"], s["version"])
        assert not s["freeze"]["covered"] and "unmapped_accounts" in s["freeze"]["gaps"]
        s = recovery.import_recovery_fact(k, actor, proof, s["version"])
        assert s["facts"][0]["matched_intent_id"] is None and s["facts"][0]["scope_id"] == w.project
        assert len(s["charges"]) == 2 and all(not c["posted"] for c in s["charges"])
        with pytest.raises(DomainError):
            recovery.settle_charge(
                k, actor, s["facts"][0]["charge_id"], proof, s["version"], "missing accounts"
            )
        with pytest.raises(DomainError):
            recovery.release(k, actor, w.project, s["version"], "missing project")
        with pytest.raises(DomainError):
            pause(k, actor, False)
        assert not any(
            k.rows(name) for name in ("_entries", "runs", "_charges", "_attempts", "projects", "budgets")
        )
        assert len(receiver.records(None)) == 1


def test_t19_queued_run_prevents_checkpoint_even_when_paused(tmp_path):
    with database() as db:
        k = Kernel(db, Settings(tmp_path / "files", tmp_path / "independent"))
        _, actor = owner(k)
        w, _, _ = prepare(k)
        [run] = w.schedule()
        pause(k, actor)
        with pytest.raises(DomainError, match="CAPACITY_BUSY"):
            backup.save(k, actor, tmp_path / "backup", recovery=True)
        assert k.row("runs", run["id"])["data"]["state"] == "queued" and calls(k)["reserved"] == 1
        assert not (tmp_path / "backup").exists()
