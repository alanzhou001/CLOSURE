"""T10. Two approved copies, a lost response and a real PostgreSQL service restart."""

import json
import os
from pathlib import Path

import pytest
from closure import backup, budget, effects, execution, knowledge, verification
from closure.api import create_app
from closure.core import DomainError, uid
from closure.db import connect, migrate
from closure.kernel import Kernel, Settings
from closure.simulator import Receiver
from fastapi.testclient import TestClient

from tests.private_pg import private_pg
from tests.test_runtime_effects import gateway_claim, prepare, reconcile
from tests.test_runtime_transactions import calls

BASE = "/api/v1"


def _client(k):
    return TestClient(create_app(k), base_url=k.settings.origin, headers={"X-Closure-Contract": "1.3.0"})


def _owner(k, client):
    client.headers.update({"Origin": k.settings.origin})
    pairing = client.post(BASE + "/session/pair", json={"pairing_token": k.pairing()})
    assert pairing.status_code == 204, pairing.text
    csrf = client.get(BASE + "/session/csrf").json()["csrf_token"]
    client.headers.update({"X-CSRF-Token": csrf})


def _post(client, path, body, key=None):
    reply = client.post(BASE + path, json=body, headers={"Idempotency-Key": key or uid()})
    assert reply.status_code == 200, reply.text
    return reply.json()


def _command(owner, name, row, payload):
    return _post(
        owner, "/commands", {"type": name, "expected_version": row["version"], "payload": payload}
    )


def _pause(k, owner, paused):
    state = k.rows("system")[0]
    _command(owner, "system.pause", state, {"paused": paused, "reason": "T10 service restart"})


def _business(k, worker, w):
    [run] = w.schedule()
    worker.headers["Authorization"] = "Bearer " + w.worker_token
    claim = _post(worker, "/worker/claim", {"runtime_ids": [w.runtime]})["lease"]
    assert claim["run_id"] == run["id"]
    cred = _post(worker, "/worker/exchange", {"claim_id": claim["claim_id"]})
    worker.headers["Authorization"] = "Bearer " + cred["run_token"]
    lease = worker.get(BASE + "/worker/lease").json()
    assert lease["segment_kind"] in ("work", "resume")
    charge = k.atomic(lambda tx: budget.begin(tx, run["id"], "business"))
    k.atomic(lambda tx: budget.settle(tx, charge, 1))
    return {"run_id": run["id"], "fence": lease["fence"]}, lease


def _send(k, worker, owner, w, gateway, action, slot, fault=None):
    claim, lease = _business(k, worker, w)
    assert len(lease["actions"]) == (0 if slot == "first" else 1)
    action = action | {"target": action["target"] | {"slot": slot}}
    proposal = claim | {"slot": slot, "action": action}
    key = uid()
    reply = _post(worker, "/worker/effect", proposal, key)
    approval = k.row("approvals", reply["resource"]["id"])
    assert k.row("runs", claim["run_id"])["data"]["state"] == "yielded"
    second = worker.post(BASE + "/worker/effect", json=proposal, headers={"Idempotency-Key": uid()})
    assert second.status_code in (401, 403, 409)
    worker.headers["Authorization"] = "Bearer " + w.worker_token
    receipt = worker.get(BASE + "/worker/receipts/" + key)
    assert receipt.json()["status"] == "committed"
    _command(
        owner,
        "approval.resolve",
        approval,
        {
            "approval_id": approval["id"],
            "action_digest": approval["data"]["action_digest"],
            "verdict": "approved",
        },
    )
    run_id = gateway_claim(k, w, gateway)
    attempt = effects.dispatch(k, run_id, fault)
    assert attempt["state"] == ("unknown" if fault else "confirmed")
    return run_id, approval["data"]["intent_id"]


def _measure(k, intents, receiver):
    """Compare the application's observations with an independently durable receiver."""
    account = calls(k)
    actions = [k.row("effects", intent)["data"] for intent in intents]
    return {
        "paused": k.rows("system")[0]["data"]["paused"],
        "task": k.rows("tasks")[0]["data"]["state"],
        "runs": [r["data"]["state"] for r in k.rows("runs")],
        "approvals": [a["data"]["status"] for a in k.rows("approvals")],
        "actions": [a["status"]["state"] for a in actions],
        "send_attempts": [len(a["attempts"]) for a in actions],
        "independent_deliveries": [len(receiver.receipts(i)) for i in intents],
        "unresolved": sum(r["data"]["unresolved"] for r in k.rows("reconciliations")),
        "calls": {key: account[key] for key in ("settled", "reserved", "unsettled")},
    }


def _checkpoint(k, owner, intents, receiver, root):
    """Restore into another server, keep it locked and never re-use the receiver for writes."""
    actor = k.authenticate(owner.cookies["closure_session"])
    saved = backup.save(k, actor, root / "checkpoint")
    with private_pg() as other:
        destination = connect(other.url)
        try:
            migrate(destination)
            files = root / "readback-files"
            info = backup.readback(saved, destination, files)
            assert info["files"]
            for key in info["files"]:
                assert knowledge.read_file(files, key) == knowledge.read_file(k.settings.files, key)
            restored = Kernel(destination, Settings(files=files, receiver=root / "unused-receiver"))
            state = restored.rows("system")[0]
            assert state["data"]["paused"] and state["meta"]["readback"]
            assert state["meta"]["instance_epoch"] != k.rows("system")[0]["meta"]["instance_epoch"]
            with k.engine.connect() as primary, destination.connect() as isolated:
                for table in ("effect_attempts", "reservation_details", "events", "commands", "outbox"):
                    query = f"SELECT * FROM {table} ORDER BY 1,2"
                    rows = primary.exec_driver_sql(query).all()
                    assert rows and rows == isolated.exec_driver_sql(query).all()
                assert isolated.exec_driver_sql("SELECT count(*) FROM tokens").scalar_one() == 0
            for kind in (
                "runs",
                "approvals",
                "effects",
                "reconciliations",
                "budgets",
                "reservations",
                "_charges",
                "_entries",
                "_receipts",
            ):
                rows = k.rows(kind)
                assert rows and restored.rows(kind) == rows
            assert not restored.settings.receiver.exists()
            snapshot = _measure(restored, intents, receiver)
            return {
                "cursor": info["cursor"],
                "verified_files": len(info["files"]),
                "isolated": True,
                "observed": snapshot,
            }
        finally:
            destination.dispose()


def test_t10_dual_effects_pg_restart_and_independent_verification(tmp_path):
    settings = Settings(files=tmp_path / "files", receiver=tmp_path / "receiver")
    with private_pg() as pg:
        engine = connect(pg.url)
        try:
            migrate(engine)
            k = Kernel(engine, settings)
            with engine.connect() as conn:
                before = conn.exec_driver_sql("select pg_postmaster_start_time()").scalar_one()
            w, gateway, action = prepare(k)
            with _client(k) as owner, _client(k) as worker:
                _owner(k, owner)
                a, first = _send(k, worker, owner, w, gateway, action, "first")
                b, second = _send(k, worker, owner, w, gateway, action, "second", "lost_receipt")
                assert k.row("runs", a)["data"]["state"] == "yielded"
                assert k.row("runs", b)["data"]["state"] == "unknown"
                assert k.rows("tasks")[0]["data"]["state"] == "blocked"
                _pause(k, owner, True)
                intents = (first, second)
                receiver = Receiver(settings.receiver)
                frozen = _measure(k, intents, receiver)
                assert frozen["actions"] == ["confirmed", "unknown"]
                assert frozen["calls"] == {"settled": 3, "reserved": 1, "unsettled": 1}
                assert frozen["unresolved"] == 1
                assert frozen["send_attempts"] == frozen["independent_deliveries"] == [1, 1]
                assert frozen["paused"]
                readback = _checkpoint(k, owner, intents, receiver, tmp_path)
                assert readback["observed"] == frozen
            engine.dispose()
            pg.restart()
            engine = connect(pg.url)
            with engine.connect() as conn:
                after = conn.exec_driver_sql("select pg_postmaster_start_time()").scalar_one()
                assert after > before
            k = Kernel(engine, Settings(files=settings.files, receiver=settings.receiver))
            w.kernel = k
            receiver = Receiver(settings.receiver)
            assert k.rows("system")[0]["data"]["paused"]
            k.atomic(execution.sweep)
            assert not w.schedule()
            restarted = _measure(k, intents, receiver)
            assert restarted == frozen
            with _client(k) as owner, _client(k) as worker:
                _owner(k, owner)
                _pause(k, owner, False)
                for run_id in [a, b, b]:
                    with pytest.raises(DomainError):
                        effects.dispatch(k, run_id)
                assert not w.schedule()
                [proof] = receiver.receipts(second)
                assert calls(k)["unsettled"] == 1
                reconcile(k, b, proof)
                assert k.row("runs", b)["data"]["state"] == "unknown"
                assert calls(k)["unsettled"] == 1
                reconciled = _measure(k, intents, receiver)
                assert reconciled["unresolved"] == 0 and reconciled["calls"] == frozen["calls"]
                [reservation] = [r for r in k.rows("reservations") if r["data"]["run_id"] == b]
                _command(
                    owner,
                    "budget.reconcile",
                    reservation,
                    {
                        "reservation_id": reservation["id"],
                        "detail_id": reservation["data"]["details"][0]["id"],
                        "unit": "calls",
                        "outcome": "actual",
                        "amount": 1,
                        "evidence": [proof],
                        "reason": "Local receiver confirmed one copy",
                    },
                )
                claim, lease = _business(k, worker, w)
                assert lease["segment_kind"] == "resume"
                assert [s["state"] for s in lease["actions"]] == ["confirmed", "confirmed"]
                artifact = _post(
                    worker, "/worker/artifact", claim | {"mime": "text/plain", "data_base64": "ZG9uZQ=="}
                )
                output = {"kind": "artifact", "id": artifact["id"], "version": artifact["version"]}
                result = {
                    "status": "succeeded",
                    "output_refs": [output],
                    "error_code": None,
                    "usage": [{"unit": "calls", "amount": 1}],
                }
                _post(worker, "/worker/finish", claim | {"result": result})
                assert k.rows("tasks")[0]["data"]["state"] == "verifying"
                assert k.atomic(verification.autocheck) == 1
                assert k.rows("tasks")[0]["data"]["state"] == "succeeded"
            assert len(k.rows("runs")) == 5
            assert len({r["data"]["execution_round_id"] for r in k.rows("runs")}) == 1
            assert [a["data"]["status"] for a in k.rows("approvals")] == ["consumed", "consumed"]
            assert len(k.rows("_charges")) == 5
            assert calls(k)["settled"] == 5 and calls(k)["reserved"] == calls(k)["unsettled"] == 0
            for intent in [first, second]:
                [proof] = receiver.receipts(intent)
                assert receiver.copy_bytes(proof) == b"abc"
            verified = _measure(k, intents, receiver)
            assert verified["send_attempts"] == verified["independent_deliveries"] == [1, 1]
            if folder := os.environ.get("CLOSURE_EVIDENCE"):
                output = Path(folder)
                output.mkdir(exist_ok=True, parents=True)
                result = {
                    "test": "T10",
                    "postgres_start_before": before.isoformat(),
                    "postgres_start_after": after.isoformat(),
                    "before_restart": frozen,
                    "backup": readback,
                    "after_restart": restarted,
                    "after_effect_reconciliation": reconciled,
                    "after_independent_verification": verified,
                }
                (output / "restart.json").write_text(json.dumps(result, indent=2) + "\n")
        finally:
            engine.dispose()
