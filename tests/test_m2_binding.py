"""T16. Verify the exact trusted API result before a live worker can claim success."""

import base64
import hashlib
import json

import pytest
from closure import budget, execution, gateway, knowledge, live, stages
from closure.core import GLOBAL, DomainError, ref

from tests.support import task, worker, world
from tests.test_domain_transactions import accepted
from tests.test_m2_gateway import enable, permit, registered

ANSWER = {"n": 4, "sum": 20, "mean": 5.0}
BODY = json.dumps(ANSWER, separators=(",", ":")).encode()


@pytest.fixture
def job(kernel, request):
    w = world(kernel)
    enable(kernel, permit(kernel))
    kernel.atomic(lambda tx: stages.record(tx, "M2-03a", True, {"fixture": True}))
    runtime = registered(kernel, w, "gateway.json", "runtime")
    mid = registered(kernel, w, "api.deepseek", "model")

    def fake(rule, op, fields):
        return gateway.Reply(
            {"available": True, "answer": ANSWER, "model": gateway.MODELS[rule.provider]}, 11, 7
        )

    kernel.settings.transport = fake
    assert live.probe(kernel, kernel.owner, runtime)["available"]
    w.account = kernel.command(
        "budget.configure",
        {
            "mode": "live",
            "unit": "calls",
            "scope": {"kind": "global", "id": GLOBAL},
            "limit_amount": 3,
            "parent_id": None,
            "account_id": None,
        },
    )["resource"]["id"]
    agent = live.agent(kernel.command, w.project, w.spec, runtime, [mid], "fixture")
    _, source = accepted(kernel, w.project)
    w.runtime = runtime
    w.worker, w.w, w.worker_token = worker(kernel, w.project, runtime)
    count = getattr(request, "param", 1)
    w.graph(
        [
            task(f"bound{i}", criteria=["计算正确"], assigned_agent_id=agent, required_inputs=[source])
            for i in range(count)
        ]
    )
    assert len(w.schedule()) == count
    w.lease, w.actor = w.claim()
    w.rid = w.lease["run_id"]
    w.context = kernel.atomic(lambda tx: knowledge.context(tx, tx.get("runs", w.rid)), w.actor)
    return w


@pytest.mark.parametrize("job", [2], indirect=True)
def test_t16_already_claimed_live_sibling_rechecks_unknown_account_before_call(kernel, job):
    second, _ = job.claim()
    first_charge = kernel.atomic(lambda tx: budget.begin(tx, job.rid, "provider"))
    kernel.atomic(lambda tx: budget.settle(tx, first_charge, None))
    with pytest.raises(DomainError) as err:
        kernel.atomic(lambda tx: budget.begin(tx, second["run_id"], "provider"))
    assert err.value.code == "BUDGET_EXCEEDED"
    assert len(kernel.rows("_charges")) == 1
    kernel.atomic(lambda tx: budget.settle(tx, first_charge, 1))
    assert kernel.atomic(lambda tx: budget.begin(tx, second["run_id"], "provider"))


def invoke(w):
    def read(proof):
        return w.kernel.atomic(
            lambda tx: knowledge.content(
                tx, proof["kind"], proof["id"], proof["version"], run=tx.get("runs", w.rid)
            ),
            w.actor,
        )

    return live.invoke(w.kernel, w.lease, w.context, read)


def finish(w, body=BODY, mime="application/json", twice=False):
    kernel = w.kernel
    payload = {"run_id": w.rid, "fence": w.lease["fence"]}
    uploaded = kernel.atomic(
        lambda tx: knowledge.upload(
            tx,
            payload | {"mime": mime, "data_base64": base64.b64encode(body).decode()},
            tx.get("runs", w.rid),
        ),
        w.actor,
    )
    output = ref(kernel.row("artifacts", uploaded["id"]))
    payload["result"] = {
        "status": "succeeded",
        "output_refs": [output] * (2 if twice else 1),
        "usage": [{"unit": "calls", "amount": 1}],
        "error_code": None,
    }
    return kernel.atomic(lambda tx: execution.finish(tx, tx.get("runs", w.rid), payload), w.actor)


@pytest.mark.parametrize("meter", [False, True])
def test_t16_worker_cannot_imitate_paid_provider_even_with_synthetic_usage(kernel, job, meter):
    if meter:
        charge = kernel.atomic(lambda tx: budget.begin(tx, job.rid, "unrelated"))
        kernel.atomic(lambda tx: budget.settle(tx, charge, 1))
    with pytest.raises(DomainError) as err:
        finish(job)
    assert err.value.code == "EVIDENCE_MISMATCH"
    assert kernel.row("runs", job.rid)["data"]["state"] == "running"
    assert not kernel.rows("reviews")


def test_t16_wrong_snapshot_never_authorizes_egress(kernel, job):
    job.context["input_manifest_hash"] = "0" * 64
    kernel.settings.transport = lambda *_: pytest.fail("unexpected call")
    with pytest.raises(DomainError):
        invoke(job)
    assert not kernel.rows("_charges") and len(kernel.rows("_m2_calls")) == 2


def test_t16_live_digest_rejects_substitution_extra_material_or_wrong_mime(kernel, job):
    assert invoke(job) == ("application/json", BODY)
    [call] = [c for c in kernel.rows("_m2_calls") if c["data"]["operation"] == "call"]
    assert call["meta"]["output_sha256"] == hashlib.sha256(BODY).hexdigest()
    for changes in [{"body": BODY + b" "}, {"mime": "text/plain"}, {"twice": True}]:
        with pytest.raises(DomainError) as err:
            finish(job, **changes)
        assert err.value.code == "EVIDENCE_MISMATCH"
    assert finish(job)["data"]["state"] == "succeeded"
    assert kernel.row("tasks", job.lease["task_id"])["data"]["state"] == "verifying"
    assert kernel.row("budgets", job.account)["data"]["settled"] == 1


@pytest.mark.parametrize("outcome", ["in_flight", "rejected", "silent"])
def test_t16_unusable_provider_result_can_never_become_a_worker_success(kernel, job, outcome):
    def send(*_):
        if outcome == "in_flight":
            with pytest.raises(DomainError):
                finish(job)
        if outcome == "silent":
            raise TimeoutError
        return gateway.Reply({"available": False, "reason": "http_503"})

    kernel.settings.transport = send
    with pytest.raises(DomainError):
        invoke(job)
    with pytest.raises(DomainError) as err:
        finish(job)
    assert err.value.code == "EVIDENCE_MISMATCH"
    assert not kernel.rows("reviews")


@pytest.mark.parametrize("reply", [True, False])
def test_t16_late_receipt_only_reconciles_trusted_usage_after_stop(kernel, job, reply):
    def stop_then_reply(*_):
        kernel.atomic(lambda tx: execution.stop(tx, tx.get("runs", job.rid), "TEST_STOP"))
        assert kernel.row("budgets", job.account)["data"]["unsettled"] == 1
        if not reply:
            raise TimeoutError
        return gateway.Reply({"available": True, "answer": ANSWER}, 17, 11)

    kernel.settings.transport = stop_then_reply
    with pytest.raises(DomainError):
        invoke(job)
    [charge] = kernel.rows("_charges")
    [call] = [c for c in kernel.rows("_m2_calls") if c["data"]["operation"] == "call"]
    assert charge["data"]["state"] == ("settled" if reply else "unknown")
    assert call["data"]["state"] == ("confirmed" if reply else "unknown")
    assert "output_sha256" not in call["meta"]
    account = kernel.row("budgets", job.account)["data"]
    assert (account["settled"], account["reserved"], account["unsettled"]) == (
        (1, 0, 0) if reply else (0, 1, 1)
    )
    run = kernel.row("runs", job.rid)["data"]
    assert run["state"] == "cancelled"
    assert run["usage"] == [{"unit": "calls", "amount": 1 if reply else None}]
    assert not kernel.rows("reviews")
