"""Real command paths and PostgreSQL isolation. Never seed approvals, claims or verdicts."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest


def race(left, right):
    gate = Barrier(2, timeout=20)

    def enter(callback):
        gate.wait()
        return callback()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(enter, cb) for cb in (left, right)]
        return [f.result(timeout=30) for f in futures]


def control(kernel, paused):
    state = kernel.rows("system")[0]
    return kernel.command("system.pause", {"paused": paused, "reason": "runtime test"}, state["version"])


def calls(kernel):
    accounts = [
        account["data"]
        for account in kernel.rows("budgets")
        if account["data"]["scope"]["kind"] == "global" and account["data"]["unit"] == "calls"
    ]
    assert len(accounts) == 1
    return accounts[0]


def test_t09_last_slot_is_reserved_once_and_survives_pause(kernel):
    from closure import execution
    from closure.core import DomainError

    from tests.support import task, world

    w = world(kernel)
    kernel.settings.global_slots = 1
    w.graph([task("A", priority=1), task("B", priority=100)])
    assert sum(map(len, race(w.schedule, w.schedule))) == 1
    [run] = kernel.rows("runs")
    assert run["data"]["state"] == "queued"
    assert calls(kernel)["reserved"] == 1
    assert kernel.row("tasks", run["data"]["task_id"])["data"]["priority"] == 100
    control(kernel, True)
    with pytest.raises(DomainError) as err:
        kernel.atomic(lambda tx: execution.claim(tx, {"runtime_ids": [w.runtime]}), actor=w.w)
    assert err.value.code == "PAUSED"
    assert calls(kernel)["reserved"] == 1
    control(kernel, False)
    lease, _ = w.claim()
    assert lease["run_id"] == run["id"]
    assert len(kernel.rows("reservations")) == 1
    assert calls(kernel)["reserved"] == 1


def test_t09_rotate_expire_and_recover_without_reclaiming_same_run(kernel):
    from closure import execution
    from closure.core import DomainError, parse

    from tests.support import task, worker, world

    w = world(kernel)
    w.graph([task("A")])
    [first] = w.schedule()
    request = {"runtime_ids": [w.runtime]}
    claim = kernel.atomic(lambda tx: execution.claim(tx, request), actor=w.w)["lease"]
    assert first["id"] == claim["run_id"]
    assert kernel.atomic(lambda tx: execution.claim(tx, request), actor=w.w)["lease"] is None

    def exchange():
        return kernel.atomic(
            lambda tx: execution.exchange(tx, {"claim_id": claim["claim_id"]}), actor=w.w
        )["run_token"]

    first_token = exchange()
    current_token = exchange()
    assert first_token != current_token
    assert kernel.row("runs", first["id"])["data"]["lease_until"] == claim["lease_until"]

    def lease(token):
        actor = kernel.authenticate(token)
        return kernel.atomic(lambda tx: execution.lease(tx, tx.get("runs", first["id"])), actor=actor)

    assert lease(current_token)["fence"] == claim["fence"]
    with pytest.raises(DomainError):
        lease(first_token)
    kernel.settings.clock = lambda: parse(claim["lease_until"])
    with pytest.raises(DomainError):
        lease(current_token)
    with pytest.raises(DomainError):
        exchange()
    kernel.atomic(execution.sweep)
    assert kernel.row("runs", first["id"])["data"]["state"] == "unknown"
    assert calls(kernel)["reserved"] == calls(kernel)["settled"] == 0
    [second] = w.schedule()
    assert second["id"] != first["id"]
    assert second["data"]["attempt"] == 2
    _, other, _ = worker(kernel, w.project, w.runtime)
    second_claim = kernel.atomic(lambda tx: execution.claim(tx, request), actor=other)["lease"]
    assert second_claim["run_id"] == second["id"]
    assert kernel.row("tasks", first["data"]["task_id"])["data"]["execution_rounds"] == 2


def test_t08_t43_budget_contention_unknown_and_late_metering(kernel):
    from closure import budget, execution
    from closure.core import DomainError

    from tests.support import task, world

    w = world(kernel, limit=10)
    runtime = kernel.row("capabilities", w.runtime)
    kernel.command(
        "capability.configure",
        {
            "capability_id": w.runtime,
            "alias": runtime["data"]["alias"],
            "mode": "simulated",
            "kind": "runtime",
            "config_ref": "simulator.batch7",
            "enabled": True,
        },
        runtime["version"],
    )
    w.graph([task("A"), task("B")])
    assert sum(map(len, race(w.schedule, w.schedule))) == 1
    assert calls(kernel)["reserved"] == 7
    lease, actor = w.claim()
    run_id = lease["run_id"]

    def begin(tx):
        return budget.begin(tx, run_id, "call-1", cap=7)

    with pytest.raises(DomainError):
        kernel.atomic(begin, actor=actor)
    charge = kernel.atomic(begin)
    assert kernel.atomic(begin) == charge
    with pytest.raises(DomainError):
        kernel.atomic(lambda tx: budget.begin(tx, run_id, "call-2", cap=1))
    kernel.atomic(lambda tx: budget.settle(tx, charge, None))
    kernel.atomic(lambda tx: execution.stop(tx, tx.get("runs", run_id), "test_stop"))
    assert calls(kernel)["reserved"] == calls(kernel)["unsettled"] == 7
    assert calls(kernel)["settled"] == 0
    kernel.atomic(lambda tx: budget.settle(tx, charge, 5))
    kernel.atomic(lambda tx: budget.settle(tx, charge, 5))
    assert calls(kernel)["settled"] == 5
    assert calls(kernel)["reserved"] == calls(kernel)["unsettled"] == 0
    [reservation] = kernel.rows("reservations")
    assert reservation["data"]["actual"] == 5
    assert [detail["charge_id"] for detail in reservation["data"]["details"]] == [charge]


def test_t08_record_overage_and_block_even_small_new_calls(kernel):
    from closure import budget

    from tests.support import task, world

    w = world(kernel, limit=10)
    w.graph([task("A")])
    [run] = w.schedule()
    w.claim()
    cid = kernel.atomic(lambda tx: budget.begin(tx, run["id"], "overage"))
    kernel.atomic(lambda tx: budget.settle(tx, cid, 11))
    assert calls(kernel)["settled"] == 11
    assert calls(kernel)["excess"] == 1
    assert calls(kernel)["frozen"]
    assert calls(kernel)["reserved"] == 0


def test_t13_resume_does_not_restore_old_tickets(kernel):
    from closure import execution
    from closure.core import DomainError

    from tests.support import task, world

    w = world(kernel)
    w.graph([task("A")])
    w.schedule()
    lease, actor = w.claim()
    control(kernel, True)
    control(kernel, False)
    with pytest.raises(DomainError):
        kernel.atomic(lambda tx: execution.lease(tx, tx.get("runs", lease["run_id"])), actor=actor)
    kernel.atomic(execution.sweep)
    assert kernel.row("runs", lease["run_id"])["data"]["state"] in ("cancelled", "unknown")
    assert calls(kernel)["reserved"] == 0


def test_t09_durable_clock_checked_again_before_heartbeat_commit(kernel):
    from closure import execution
    from closure.core import DomainError, parse

    from tests.support import task, world

    w = world(kernel)
    w.graph([task("A")])
    w.schedule()
    lease, actor = w.claim()
    deadline = parse(lease["lease_until"])
    kernel.settings.clock = lambda: deadline - timedelta(seconds=1)
    cred = kernel.atomic(lambda tx: execution.exchange(tx, {"claim_id": actor["claim_id"]}), w.w)
    actor = kernel.authenticate(cred["run_token"])
    observed = []

    def heartbeat_then_wait(tx):
        run = tx.get("runs", lease["run_id"])
        execution.heartbeat(tx, run, {"run_id": run["id"], "fence": lease["fence"]})
        observed.append("before_commit")
        kernel.settings.clock = lambda: deadline

    with pytest.raises(DomainError):
        kernel.atomic(heartbeat_then_wait, actor=actor)
    assert observed == ["before_commit"]
    assert kernel.row("runs", lease["run_id"])["data"]["lease_until"] == lease["lease_until"]


def test_t08_capped_correction_applies_once_to_all_affected_accounts(kernel):
    from closure import budget, execution, knowledge
    from closure.core import DomainError

    from tests.support import task, world

    w = world(kernel, limit=10)
    [global_account] = kernel.rows("budgets")
    kernel.command(
        "budget.configure",
        {
            "scope": {"kind": "project", "id": w.project},
            "unit": "calls",
            "limit_amount": 3,
            "mode": "simulated",
            "parent_id": global_account["id"],
            "account_id": None,
        },
    )
    w.graph([task("A")])
    [run] = w.schedule()
    w.claim()
    charge = kernel.atomic(lambda tx: budget.begin(tx, run["id"], "awaiting-receipt"))
    kernel.atomic(lambda tx: budget.settle(tx, charge, None))
    kernel.atomic(lambda tx: execution.stop(tx, tx.get("runs", run["id"]), "unknown-meter"))
    still_pending = kernel.rows("reservations")
    assert len(still_pending) == 2
    assert {r["data"]["details"][0]["charge_id"] for r in still_pending} == {charge}
    assert all(row["data"]["unsettled"] == row["data"]["reserved"] == 1 for row in kernel.rows("budgets"))

    def receipt():
        file = kernel.atomic(
            lambda tx: knowledge.upload(
                tx,
                {
                    "project_id": w.project,
                    "mime": "text/plain",
                    "source": "test-invoice",
                    "data_base64": "Y2FwcGVk",
                },
            ),
            actor=kernel.owner,
        )
        return {
            "kind": "artifact",
            "id": file["id"],
            "version": file["version"],
            "sha256": file["sha256"],
        }

    row = still_pending[0]
    proof = receipt()
    payload = {
        "reservation_id": row["id"],
        "detail_id": row["data"]["details"][0]["id"],
        "unit": "calls",
        "outcome": "capped",
        "amount": 1,
        "evidence": [proof],
        "reason": "estimate, pending a signed invoice",
    }
    with pytest.raises(DomainError):
        kernel.command("budget.reconcile", payload | {"amount": 2}, row["version"])
    with pytest.raises(DomainError):
        kernel.command(
            "budget.reconcile", payload | {"evidence": [proof | {"sha256": "0" * 64}]}, row["version"]
        )
    kernel.command("budget.reconcile", payload, row["version"])
    assert all(r["data"]["state"] == "capped" for r in kernel.rows("reservations"))
    assert all(r["data"]["settled"] == 1 for r in kernel.rows("budgets"))
    kernel.atomic(lambda tx: budget.settle(tx, charge, 0))
    kernel.atomic(lambda tx: budget.settle(tx, charge, 0))
    for account in kernel.rows("budgets"):
        data = account["data"]
        assert data["settled"] == data["reserved"] == data["unsettled"] == 0
        assert data["config_revision"] == 1
    assert all(r["data"]["actual"] == 0 for r in kernel.rows("reservations"))


def test_t08_unusable_tool_is_excluded_before_priority(kernel):
    from tests.support import task, world

    w = world(kernel)
    tool = kernel.command(
        "capability.configure",
        {
            "capability_id": None,
            "alias": "missing_authorization",
            "kind": "tool",
            "config_ref": "simulator.copy",
            "enabled": True,
            "mode": "simulated",
        },
    )["resource"]["id"]
    ids = w.graph([task("A", priority=100, required_tool_ids=[tool]), task("B", priority=0)])
    [chosen] = w.schedule()
    assert chosen["data"]["task_id"] == ids["B"]
    excluded = [d["data"] for d in kernel.rows("decisions") if d["data"]["task_id"] == ids["A"]]
    assert excluded and excluded[0]["chosen"] is None
    assert excluded[0]["estimate"] == []
    assert excluded[0]["candidates"][0]["exclusion_reasons"]


def test_t09_queued_cancellation_not_counted_as_a_round(kernel):
    from tests.support import task, world

    w = world(kernel)
    ids = w.graph([task("A")])
    [run] = w.schedule()
    item = kernel.row("tasks", ids["A"])
    kernel.command(
        "task.control", {"task_id": ids["A"], "action": "block", "reason": "wait"}, item["version"]
    )
    assert kernel.row("runs", run["id"])["data"]["state"] == "cancelled"
    assert calls(kernel)["reserved"] == 0
    item = kernel.row("tasks", ids["A"])
    assert item["data"]["attempts"] == 1
    assert item["data"]["execution_rounds"] == 0


def test_t08_eligibility_clock_excludes_paused_intervals(kernel):
    from tests.support import task, world

    now = kernel.settings.clock()
    kernel.settings.clock = lambda: now
    w = world(kernel)
    w.graph([task("A")])
    kernel.settings.clock = lambda: now + timedelta(seconds=32)
    control(kernel, True)
    kernel.settings.clock = lambda: now + timedelta(seconds=600)
    control(kernel, False)
    kernel.settings.clock = lambda: now + timedelta(seconds=610)
    [run] = w.schedule()
    candidate = kernel.row("decisions", run["data"]["decision_id"])["data"]["chosen"]
    assert candidate["eligible_wait_seconds"] == 42


def test_t09_token_rotates_on_live_claim_without_extending_it(kernel):
    from closure import execution
    from closure.core import DomainError, parse

    from tests.support import task, world

    clock = kernel.settings.clock()
    kernel.settings.clock = lambda: clock
    w = world(kernel)
    w.graph([task("A")])
    [run] = w.schedule()
    lease, actor = w.claim()
    expiry = clock + timedelta(seconds=kernel.settings.token_seconds)
    assert expiry < parse(lease["lease_until"])
    kernel.settings.clock = lambda: expiry
    with pytest.raises(DomainError):
        kernel.atomic(lambda tx: execution.lease(tx, tx.get("runs", run["id"])), actor)
    cred = kernel.atomic(lambda tx: execution.exchange(tx, {"claim_id": actor["claim_id"]}), w.w)
    next_actor = kernel.authenticate(cred["run_token"])
    renewed_claim = kernel.atomic(lambda tx: execution.lease(tx, tx.get("runs", run["id"])), next_actor)
    assert renewed_claim["lease_until"] == lease["lease_until"]


def test_t09_global_three_project_one_two_schedulers_one_slot(kernel):
    from tests.support import World, task, worker, world

    first = world(kernel)
    project = kernel.command("project.create", {"mission_id": first.mission, "name": "second"})[
        "resource"
    ]["id"]
    agent = kernel.command(
        "agent.create",
        {
            "project_id": project,
            "spec": first.spec | {"context_scope_ids": [project]},
            "allocations": [],
        },
    )["resource"]["id"]
    for ident, actions in [
        (first.runtime, ["runtime.execute"]),
        (first.policy, ["context.read", "artifact.read", "artifact.upload"]),
    ]:
        kernel.command(
            "grant.configure",
            {
                "action": "grant",
                "principal_id": agent,
                "grant_id": None,
                "expires_at": None,
                "scope": {"kind": "project", "id": project},
                "capability_id": ident,
                "actions": actions,
            },
        )
    second = World(
        kernel=kernel, project=project, mission=first.mission, runtime=first.runtime, agent=agent
    )
    second.worker, second.w, second.worker_token = worker(kernel, project, first.runtime)
    second.graph([task("other1"), task("other2")])
    assert len(second.schedule()) == 2
    first.graph([task("high", priority=90), task("medium", priority=70), task("low", priority=10)])
    # Fill one of two project slots, then let two full-capacity schedulers compete.
    kernel.settings.global_slots = 3
    assert len(first.schedule()) == 1
    kernel.settings.global_slots = 4
    assert sum(map(len, race(first.schedule, first.schedule))) == 1
    active = [r for r in kernel.rows("runs") if r["data"]["state"] in ("queued", "running")]
    assert len(active) == 4 and sum(r["meta"]["project_id"] == first.project for r in active) == 2
    assert len(kernel.rows("reservations")) == 4 and calls(kernel)["reserved"] == 4
    first.claim()
    assert not first.schedule()
    assert calls(kernel)["reserved"] == 4


def test_t08_block_new_constrained_account_at_claim_or_invocation(kernel):
    from closure import budget, execution
    from closure.core import DomainError

    from tests.support import task, world

    w = world(kernel)
    w.graph([task("A"), task("B")])
    assert len(w.schedule()) == 2
    lease, _ = w.claim()
    kernel.command(
        "budget.configure",
        {
            "mode": "simulated",
            "account_id": None,
            "parent_id": w.account,
            "limit_amount": 1,
            "unit": "calls",
            "scope": {"kind": "project", "id": w.project},
        },
    )
    with pytest.raises(DomainError) as exc:
        kernel.atomic(lambda tx: budget.begin(tx, lease["run_id"], "post-change"))
    assert exc.value.code == "BUDGET_EXCEEDED"
    assert (
        kernel.atomic(lambda tx: execution.claim(tx, {"runtime_ids": [w.runtime]}), w.w)["lease"] is None
    )
    assert not kernel.rows("_charges")
    assert calls(kernel)["reserved"] == 1


def test_t08_expired_deadline_and_deterministic_rank_tie(kernel):
    from closure.core import stamp

    from tests.support import task, world

    clock = kernel.settings.clock()
    kernel.settings.clock = lambda: clock
    kernel.settings.global_slots = 1
    w = world(kernel)
    ids = w.graph([task("late", priority=100, deadline=stamp(clock)), task("A"), task("B")])
    [run] = w.schedule()
    assert run["data"]["task_id"] == min(ids["A"], ids["B"])
    assert kernel.row("tasks", ids["late"])["data"]["blocked_reason"] == "DEADLINE_EXPIRED"
    choice = kernel.row("decisions", run["data"]["decision_id"])
    assert choice["meta"]["ranks"] == [[0, -2, 0, w.agent, w.runtime, ""]]


def test_t08_model_override_is_spent_once_and_cannot_select_unauthorized_fallback(kernel):
    from closure import execution

    from tests.support import task, world

    w = world(kernel)
    models = []
    for name in ("primary", "alternative"):
        models.append(
            kernel.command(
                "capability.configure",
                {
                    "alias": name,
                    "kind": "model",
                    "mode": "simulated",
                    "enabled": True,
                    "capability_id": None,
                    "config_ref": "fake.model",
                },
            )["resource"]["id"]
        )
    runtime = kernel.row("capabilities", w.runtime)
    kernel.command(
        "capability.configure",
        {
            "alias": runtime["data"]["alias"],
            "kind": "runtime",
            "mode": "simulated",
            "capability_id": w.runtime,
            "config_ref": "deterministic.csv",
            "enabled": True,
        },
        runtime["version"],
    )
    agent = kernel.row("agents", w.agent)
    spec = w.spec | {"model_id": models[0], "fallback_model_ids": [models[1]]}
    kernel.command("agent.revise", {"agent_id": w.agent, "spec": spec}, agent["version"])

    def grant(model):
        kernel.command(
            "grant.configure",
            {
                "action": "grant",
                "principal_id": w.agent,
                "grant_id": None,
                "expires_at": None,
                "scope": {"kind": "project", "id": w.project},
                "actions": ["model.invoke"],
                "capability_id": model,
            },
        )

    grant(models[0])
    ids = w.graph([task("A", model_override_id=models[1])])
    assert not w.schedule()
    blocked = kernel.row("tasks", ids["A"])
    assert not blocked["meta"]["override_run_id"]
    grant(models[1])
    kernel.command(
        "task.control",
        {"task_id": ids["A"], "action": "retry", "reason": "legal model enabled"},
        blocked["version"],
    )
    [run] = w.schedule()
    assert run["data"]["model_id"] == models[1]
    lease, actor = w.claim()
    assert lease["binding"]["spec"] == spec
    payload = {
        "run_id": run["id"],
        "fence": lease["fence"],
        "result": {
            "status": "failed",
            "error_code": "INVALID_INPUT",
            "usage": [],
            "output_refs": [],
        },
    }
    kernel.atomic(lambda tx: execution.finish(tx, tx.get("runs", run["id"]), payload), actor)
    [second] = w.schedule()
    assert second["data"]["model_id"] == models[0]
    assert kernel.row("tasks", ids["A"])["meta"]["override_run_id"] == run["id"]


def test_t09_request_waiting_on_database_lock_cannot_cross_lease_deadline(kernel):
    from time import monotonic, sleep

    from closure import execution
    from closure.core import DomainError, parse

    from tests.support import task, world

    w = world(kernel)
    w.graph([task("A")])
    w.schedule()
    lease, actor = w.claim()
    deadline = parse(lease["lease_until"])
    kernel.settings.clock = lambda: deadline - timedelta(seconds=1)
    cred = kernel.atomic(lambda tx: execution.exchange(tx, {"claim_id": actor["claim_id"]}), w.w)
    actor = kernel.authenticate(cred["run_token"])

    def request():
        def heartbeat(tx):
            return execution.heartbeat(
                tx, tx.get("runs", lease["run_id"]), {"run_id": lease["run_id"], "fence": lease["fence"]}
            )

        return kernel.atomic(heartbeat, actor)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with kernel.engine.begin() as holder:
            holder.exec_driver_sql("select id from control where id=1 for update")
            waiting = pool.submit(request)
            deadline_wall = monotonic() + 5
            while not holder.exec_driver_sql(
                "select exists(select 1 from pg_locks where not granted and pg_backend_pid() = any(pg_blocking_pids(pid)))"
            ).scalar_one():
                assert monotonic() < deadline_wall, (
                    "Worker never actually blocked on the PostgreSQL control row"
                )
                sleep(0.01)
            kernel.settings.clock = lambda: deadline
        with pytest.raises(DomainError) as exc:
            waiting.result(timeout=10)
        assert exc.value.code in ("LEASE_LOST", "INVALID_CREDENTIAL")
    assert kernel.row("runs", lease["run_id"])["data"]["lease_until"] == lease["lease_until"]
