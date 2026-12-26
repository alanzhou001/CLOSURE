"""Each step crosses a real transaction boundary. Receiver lives outside the business database."""

from datetime import timedelta

import pytest

from tests.test_runtime_transactions import calls, control, race


def prepare(kernel, *, ttl=None):
    from closure import knowledge

    from tests.support import task, worker, world

    w = world(kernel)
    tool = kernel.command(
        "capability.configure",
        {
            "capability_id": None,
            "kind": "tool",
            "alias": "simulated_copy",
            "mode": "simulated",
            "config_ref": "simulator.copy",
            "enabled": True,
        },
    )["resource"]["id"]
    agent = kernel.row("agents", w.agent)
    kernel.command(
        "agent.revise", {"agent_id": w.agent, "spec": w.spec | {"tool_ids": [tool]}}, agent["version"]
    )
    kernel.command(
        "grant.configure",
        {
            "action": "grant",
            "grant_id": None,
            "principal_id": w.agent,
            "expires_at": None,
            "scope": {"kind": "project", "id": w.project},
            "capability_id": tool,
            "actions": ["tool.invoke"],
        },
    )
    _, gateway, _ = worker(kernel, w.project, w.runtime, gateway=True)
    file = kernel.atomic(
        lambda tx: knowledge.upload(
            tx,
            {
                "project_id": w.project,
                "mime": "text/plain",
                "source": "test",
                "data_base64": "YWJj",
            },
        ),
        actor=kernel.owner,
    )
    material = {"kind": "artifact", "id": file["id"], "version": file["version"]}
    if ttl:
        from tests.test_runtime_identity import _settle_and_stop, _spawn, _work

        lease, actor = _work(kernel, w, w.agent, "delegating-parent")
        w.agent = _spawn(
            kernel, w, actor, "temporary", 5, tool_ids=[tool], kind="ephemeral", ttl_seconds=ttl
        )
        _settle_and_stop(kernel, lease, actor)
    w.graph(
        [
            task(
                "test",
                assigned_agent_id=w.agent if ttl else None,
                required_inputs=[material],
                required_tool_ids=[tool],
            )
        ]
    )
    action = {
        "mode": "simulated",
        "tool_id": tool,
        "tool_revision": 1,
        "target": {"namespace": "local-simulator", "slot": "destination"},
        "params": {"artifact_version": material | {"sha256": file["sha256"]}, "copies": 1},
    }
    return w, gateway, action


def propose(kernel, w, action, slot="one"):
    from closure import budget, effects
    from closure.core import DomainError

    [run] = w.schedule()
    lease, r = w.claim()
    assert lease["segment_kind"] in ("work", "resume")
    charge = kernel.atomic(lambda tx: budget.begin(tx, run["id"], "author"))
    kernel.atomic(lambda tx: budget.settle(tx, charge, 1))

    def submit(tx):
        return effects.propose(
            tx,
            tx.get("runs", run["id"]),
            {
                "run_id": run["id"],
                "fence": lease["fence"],
                "action": action,
                "slot": slot,
            },
        )

    kernel.atomic(submit, actor=r)
    assert kernel.row("runs", run["id"])["data"]["state"] == "yielded"
    with pytest.raises(DomainError):
        kernel.atomic(submit, actor=r)
    assert not w.schedule()
    [approval] = [row for row in kernel.rows("approvals") if row["data"]["status"] == "pending"]
    return approval


def approve(kernel, approval):
    from closure.core import DomainError

    body = {
        "approval_id": approval["id"],
        "action_digest": approval["data"]["action_digest"],
        "verdict": "approved",
    }
    with pytest.raises(DomainError):
        kernel.command("approval.resolve", body | {"action_digest": "0" * 64}, approval["version"])
    kernel.command("approval.resolve", body, approval["version"])


def gateway_claim(kernel, w, gateway):
    from closure import execution
    from closure.core import DomainError

    [run] = w.schedule()
    assert run["data"]["segment_kind"] == "dispatch"

    def claim(tx):
        return execution.claim(tx, {"runtime_ids": [run["data"]["runtime_id"]]})["lease"]

    assert kernel.atomic(claim, actor=w.w) is None
    claimed = kernel.atomic(claim, actor=gateway)
    cred = kernel.atomic(
        lambda tx: execution.exchange(tx, {"claim_id": claimed["claim_id"]}), actor=gateway
    )
    assert cred["allowed_actions"] == []
    r = kernel.authenticate(cred["run_token"])
    lease = kernel.atomic(lambda tx: execution.lease(tx, tx.get("runs", run["id"])), actor=r)
    assert lease["segment_kind"] == "dispatch"
    assert lease["binding"]["spec"] is None
    assert lease["binding"]["checkpoint_refs"] == []
    assert lease["graph"] is None and lease["required_inputs"] == []
    assert lease["objective"] == "执行已批准动作"
    assert len(lease["actions"]) == 1
    with pytest.raises(DomainError):
        kernel.atomic(
            lambda tx: execution.finish(
                tx,
                tx.get("runs", run["id"]),
                {
                    "run_id": run["id"],
                    "fence": lease["fence"],
                    "result": {"status": "failed", "error_code": "ERROR", "output_refs": [], "usage": []},
                },
            ),
            actor=r,
        )
    return run["id"]


def reconcile(kernel, run_id, proof, retry=False):
    from closure.core import DomainError

    case_id = kernel.row("runs", run_id)["data"]["case_id"]
    case = kernel.row("reconciliations", case_id)
    [attempt] = case["data"]["items"]
    item = {
        "intent_id": attempt["intent_id"],
        "attempt_id": attempt["id"],
        "expected_version": attempt["version"],
        "reason": "verified independently",
        "outcome": "no_effect_confirmed" if retry else "effect_confirmed",
        "evidence": [proof],
    }
    body = {
        "case_id": case_id,
        "run_id": run_id,
        "items": [item],
        "request_reapproval": [attempt["id"]] if retry else [],
    }

    def send(payload):
        kernel.command("run.reconcile", payload, case["version"])

    with pytest.raises(DomainError):
        send(body | {"items": [item | {"expected_version": 999}]})
    with pytest.raises(DomainError):
        send(body | {"items": [item | {"evidence": [proof | {"sha256": "0" * 64}]}]})
    send(body)
    with pytest.raises(DomainError):
        send(body)
    assert kernel.row("reconciliations", case_id)["data"]["unresolved"] == 0


@pytest.mark.parametrize("fault", ["lost_receipt", "no_effect"])
def test_t10_serial_actions_reconcile_without_replay(kernel, fault):
    from closure import effects, execution
    from closure.core import DomainError
    from closure.simulator import Receiver

    w, gateway, action = prepare(kernel)
    receiver = Receiver(kernel.settings.receiver)
    first = propose(kernel, w, action)
    assert calls(kernel)["settled"] == 1 and calls(kernel)["reserved"] == 0
    clock = kernel.settings.clock()
    kernel.settings.clock = lambda: clock + timedelta(seconds=91)
    approve(kernel, first)
    send_a = gateway_claim(kernel, w, gateway)
    assert effects.dispatch(kernel, send_a)["state"] == "confirmed"
    assert kernel.row("runs", send_a)["data"]["state"] == "yielded"
    second = propose(kernel, w, action | {"target": action["target"] | {"slot": "other"}}, "two")
    approve(kernel, second)
    send_b = gateway_claim(kernel, w, gateway)
    attempt = effects.dispatch(kernel, send_b, fault=fault)
    terminal = "failed" if fault == "no_effect" else "unknown"
    assert kernel.row("runs", send_b)["data"]["state"] == terminal
    assert not w.schedule()
    control(kernel, True)
    kernel.atomic(execution.sweep)
    control(kernel, False)
    with pytest.raises(DomainError):
        effects.dispatch(kernel, send_b)
    assert len(receiver.receipts(first["data"]["intent_id"])) == 1
    intent = second["data"]["intent_id"]
    if fault == "no_effect":
        assert not receiver.receipts(intent)
        reconcile(kernel, send_b, attempt["evidence"][0], retry=True)
        [next_approval] = [a for a in kernel.rows("approvals") if a["data"]["status"] == "pending"]
        assert next_approval["data"]["intent_id"] == intent
        assert next_approval["id"] != second["id"]
        approve(kernel, next_approval)
        send_again = gateway_claim(kernel, w, gateway)
        assert effects.dispatch(kernel, send_again)["state"] == "confirmed"
    else:
        [receipt] = receiver.receipts(intent)
        assert calls(kernel)["unsettled"] == 1
        reconcile(kernel, send_b, receipt)
        assert calls(kernel)["unsettled"] == 1
    assert kernel.row("runs", send_b)["data"]["state"] == terminal
    assert len(receiver.receipts(intent)) == 1
    [last] = w.schedule()
    lease, _ = w.claim()
    assert lease["segment_kind"] == "resume"
    assert len(lease["actions"]) == 2
    assert all(action["state"] == "confirmed" for action in lease["actions"])
    runs = kernel.rows("runs")
    assert len(runs) == (6 if fault == "no_effect" else 5)
    assert len({r["data"]["execution_round_id"] for r in runs}) == 1
    assert kernel.row("tasks", last["data"]["task_id"])["data"]["execution_rounds"] == 1


def test_t13_one_dispatch_authority_with_two_consumers(kernel):
    from closure import effects
    from closure.core import DomainError
    from closure.simulator import Receiver

    w, gateway, action = prepare(kernel)
    approval = propose(kernel, w, action)
    approve(kernel, approval)
    run_id = gateway_claim(kernel, w, gateway)

    def send():
        try:
            return effects.dispatch(kernel, run_id)["state"]
        except DomainError as error:
            assert error.status == 409
            return "conflict"

    assert sorted(race(send, send)) == ["confirmed", "conflict"]
    assert len(Receiver(kernel.settings.receiver).receipts(approval["data"]["intent_id"])) == 1


@pytest.mark.parametrize("cause", ["revoke", "pause", "tool", "grant", "expire"])
def test_t13_revocation_or_pause_before_consumption_disables_send(kernel, cause):
    from closure import effects
    from closure.core import DomainError
    from closure.simulator import Receiver

    w, gateway, action = prepare(kernel)
    approval = propose(kernel, w, action)
    approve(kernel, approval)
    run_id = gateway_claim(kernel, w, gateway)
    if cause == "revoke":
        row = kernel.row("approvals", approval["id"])
        kernel.command("approval.revoke", {"approval_id": row["id"], "reason": "stop"}, row["version"])
    elif cause == "pause":
        control(kernel, True)
    elif cause == "tool":
        tool = kernel.row("capabilities", action["tool_id"])
        kernel.command(
            "capability.configure",
            {
                "capability_id": tool["id"],
                "alias": tool["data"]["alias"],
                "mode": "simulated",
                "kind": "tool",
                "config_ref": "simulator.copy",
                "enabled": False,
            },
            tool["version"],
        )
    elif cause == "grant":
        [grant] = [g for g in kernel.rows("grants") if g["data"]["capability_id"] == action["tool_id"]]
        kernel.command(
            "grant.configure",
            {"action": "revoke", "grant_id": grant["id"], "reason": "stop"},
            grant["version"],
        )
    else:
        now = kernel.settings.clock()
        kernel.settings.clock = lambda: now + timedelta(days=1)
    with pytest.raises(DomainError):
        effects.dispatch(kernel, run_id)
    assert not Receiver(kernel.settings.receiver).receipts(approval["data"]["intent_id"])
    assert not kernel.rows("effects")[0]["data"]["attempts"]


def test_t10_authority_committed_but_send_not_observed_blocks_retry(kernel):
    from closure import effects, execution
    from closure.core import DomainError
    from closure.simulator import Receiver

    w, gateway, action = prepare(kernel)
    approval = propose(kernel, w, action)
    approve(kernel, approval)
    run_id = gateway_claim(kernel, w, gateway)
    with pytest.raises(ConnectionError):
        effects.dispatch(kernel, run_id, fault="crash_after_grant")
    assert kernel.row("approvals", approval["id"])["data"]["status"] == "consumed"
    assert kernel.rows("effects")[0]["data"]["attempts"][0]["state"] == "dispatching"
    clock = kernel.settings.clock()
    kernel.settings.clock = lambda: clock + timedelta(seconds=91)
    kernel.atomic(execution.sweep)
    kernel.atomic(execution.sweep)
    assert kernel.row("runs", run_id)["data"]["state"] == "unknown"
    assert kernel.rows("effects")[0]["data"]["attempts"][0]["state"] == "unknown"
    assert calls(kernel)["unsettled"] == 1
    assert not w.schedule()
    with pytest.raises(DomainError):
        effects.dispatch(kernel, run_id)
    assert not Receiver(kernel.settings.receiver).receipts(approval["data"]["intent_id"])


def test_t10_late_receipt_after_lost_lease_preserves_unknown_run(kernel):
    from closure import effects, execution
    from closure.core import DomainError
    from closure.simulator import Receiver

    w, gateway, action = prepare(kernel)
    pending = propose(kernel, w, action)
    approve(kernel, pending)
    run_id = gateway_claim(kernel, w, gateway)
    with pytest.raises(ConnectionError):
        effects.dispatch(kernel, run_id, fault="crash_after_receive")
    receiver = Receiver(kernel.settings.receiver)
    intent = pending["data"]["intent_id"]
    [receipt] = receiver.receipts(intent)
    assert receiver.copy_bytes(receipt) == b"abc"
    clock = kernel.settings.clock()
    kernel.settings.clock = lambda: clock + timedelta(seconds=91)
    kernel.atomic(execution.sweep)
    case_id = kernel.row("runs", run_id)["data"]["case_id"]
    [attempt] = kernel.row("reconciliations", case_id)["data"]["items"]
    assert attempt["state"] == "unknown"
    observation = {
        "intent_id": intent,
        "attempt_id": attempt["id"],
        "outcome": "confirmed",
        "provider_ref": receipt["id"],
        "evidence": [receipt],
        "usage": [{"unit": "calls", "amount": 1}],
    }
    with pytest.raises(DomainError):
        kernel.atomic(lambda tx: effects.report(tx, observation), actor=kernel.owner)
    with pytest.raises(DomainError):
        kernel.atomic(
            lambda tx: effects.report(tx, observation | {"evidence": [receipt | {"sha256": "0" * 64}]})
        )
    kernel.atomic(lambda tx: effects.report(tx, observation))
    kernel.atomic(lambda tx: effects.report(tx, observation))
    assert kernel.row("runs", run_id)["data"]["state"] == "unknown"
    assert kernel.row("reconciliations", case_id)["data"]["unresolved"] == 0
    assert calls(kernel)["settled"] == 2 and calls(kernel)["unsettled"] == 0
    [resume] = w.schedule()
    assert resume["data"]["segment_kind"] == "resume"
    assert receiver.receipts(intent) == [receipt]


def test_t10_crash_before_dispatch_authority_uses_a_new_point(kernel):
    from closure import effects, execution
    from closure.simulator import Receiver

    w, gateway, action = prepare(kernel)
    approval = propose(kernel, w, action)
    approve(kernel, approval)
    first = gateway_claim(kernel, w, gateway)
    clock = kernel.settings.clock()
    kernel.settings.clock = lambda: clock + timedelta(seconds=91)
    kernel.atomic(execution.sweep)
    kernel.atomic(execution.sweep)
    assert kernel.row("runs", first)["data"]["state"] == "unknown"
    second = gateway_claim(kernel, w, gateway)
    first_run = kernel.row("runs", first)["data"]
    second_run = kernel.row("runs", second)["data"]
    assert first_run["execution_round_id"] == second_run["execution_round_id"]
    assert first_run["recovery_point_id"] != second_run["recovery_point_id"]
    assert effects.dispatch(kernel, second)["state"] == "confirmed"
    assert len(Receiver(kernel.settings.receiver).receipts(approval["data"]["intent_id"])) == 1


@pytest.mark.parametrize("limits", [{"max_resume_segments": 1}, {"max_auto_seconds": 1}])
def test_t13_new_effect_needs_dispatch_and_resume_capacity(kernel, limits):
    from closure import effects
    from closure.core import DomainError

    w, _, action = prepare(kernel)
    spec = kernel.row("agents", w.agent)
    body = kernel.row("agent_specs", spec["data"]["current_spec_id"])["data"]["spec"]
    body["limits"].update(limits)
    kernel.command("agent.revise", {"agent_id": w.agent, "spec": body}, spec["version"])
    [run] = w.schedule()
    lease, r = w.claim()
    payload = {"run_id": run["id"], "fence": lease["fence"], "slot": "one", "action": action}
    with pytest.raises(DomainError) as error:
        kernel.atomic(lambda tx: effects.propose(tx, tx.get("runs", run["id"]), payload), actor=r)
    assert error.value.code == "NO_PROGRESS"
    assert kernel.row("runs", run["id"])["data"]["state"] == "running"
    assert not kernel.rows("effects") and not kernel.rows("approvals")


def test_t13_reconcile_during_pause_releases_only_after_resume(kernel):
    from closure import effects, execution
    from closure.simulator import Receiver

    w, gateway, action = prepare(kernel)
    approval = propose(kernel, w, action)
    approve(kernel, approval)
    run_id = gateway_claim(kernel, w, gateway)
    effects.dispatch(kernel, run_id, fault="lost_receipt")
    [receipt] = Receiver(kernel.settings.receiver).receipts(approval["data"]["intent_id"])
    control(kernel, True)
    reconcile(kernel, run_id, receipt)
    assert not w.schedule()
    control(kernel, False)
    kernel.atomic(execution.sweep)
    [resume] = w.schedule()
    assert resume["data"]["segment_kind"] == "resume"


def test_t05_t10_ttl_unresolved_archival_preserves_history_and_unknown_cost(kernel):
    from closure import effects, execution
    from closure.core import DomainError
    from closure.simulator import Receiver

    now = kernel.settings.clock()
    kernel.settings.clock = lambda: now
    w, gateway, action = prepare(kernel, ttl=40)
    approval = propose(kernel, w, action)
    approve(kernel, approval)
    run_id = gateway_claim(kernel, w, gateway)
    effects.dispatch(kernel, run_id, "lost_receipt")
    intent = approval["data"]["intent_id"]
    receiver = Receiver(kernel.settings.receiver)
    [receipt] = receiver.receipts(intent)
    kernel.settings.clock = lambda: now + timedelta(seconds=40)
    kernel.atomic(execution.sweep)
    assert kernel.row("agents", w.agent)["data"]["state"] == "archived"
    assert calls(kernel)["earmarked"] == 0
    assert calls(kernel)["reserved"] == calls(kernel)["unsettled"] == 1
    assert kernel.row("effects", intent)["data"]["attempts"][0]["state"] == "unknown"
    with pytest.raises(DomainError):
        effects.dispatch(kernel, run_id)
    reconcile(kernel, run_id, receipt)
    assert kernel.row("runs", run_id)["data"]["state"] == "unknown"
    assert kernel.row("effects", intent)["data"]["attempts"][0]["state"] == "confirmed"
    assert not w.schedule()
    assert calls(kernel)["reserved"] == calls(kernel)["unsettled"] == 1
    assert receiver.receipts(intent) == [receipt]


def _successor(k, w):
    from closure.presets import revise

    from tests.support import task

    [old] = k.rows("tasks")
    current = k.row("projects", w.project)
    next_task = task(
        "successor",
        supersedes_id=old["id"],
        required_tool_ids=old["data"]["required_tool_ids"],
        required_inputs=old["data"]["required_inputs"],
    )
    change = revise(current, old["data"]["criteria_version"], [next_task], remove_task_ids=[old["id"]])
    return k.command("graph.revise", change, current["version"])["id_map"]["successor"]


@pytest.mark.parametrize("retired", ["denied", "revoked", "expired", "superseded"])
def test_t10_unconsumed_approval_requires_explicit_successor(kernel, retired):
    from closure import execution
    from closure.core import DomainError
    from closure.simulator import Receiver

    w, _, action = prepare(kernel)
    old = propose(kernel, w, action)
    if retired == "denied":
        kernel.command(
            "approval.resolve",
            {
                "approval_id": old["id"],
                "action_digest": old["data"]["action_digest"],
                "verdict": "denied",
            },
            old["version"],
        )
    elif retired == "revoked":
        approve(kernel, old)
        approved = kernel.row("approvals", old["id"])
        kernel.command(
            "approval.revoke",
            {"approval_id": old["id"], "reason": "proposal changed"},
            approved["version"],
        )
    elif retired == "expired":
        clock = kernel.settings.clock()
        kernel.settings.clock = lambda: clock + timedelta(seconds=kernel.settings.approval_seconds + 1)
        kernel.atomic(execution.sweep)
    [old_task] = kernel.rows("tasks")
    with pytest.raises(DomainError):
        kernel.command(
            "task.control",
            {"task_id": old_task["id"], "action": "retry", "reason": "without replacement"},
            old_task["version"],
        )
    assert not w.schedule()
    successor = _successor(kernel, w)
    replacement = propose(kernel, w, action)
    assert old["data"]["intent_id"] == replacement["data"]["intent_id"]
    assert replacement["id"] != old["id"]
    assert kernel.row("tasks", successor)["data"]["execution_rounds"] == 2
    assert not Receiver(kernel.settings.receiver).receipts(old["data"]["intent_id"])


def test_t10_unknown_prevents_successor_delivery_and_late_confirmation_revives_no_cancelled_task(kernel):
    from closure import effects
    from closure.simulator import Receiver

    w, gateway, action = prepare(kernel)
    current = propose(kernel, w, action)
    approve(kernel, current)
    run_id = gateway_claim(kernel, w, gateway)
    attempt = effects.dispatch(kernel, run_id, "lost_receipt")
    old = kernel.row("runs", run_id)["data"]["task_id"]
    successor = _successor(kernel, w)
    assert not w.schedule()
    assert kernel.row("tasks", successor)["data"]["blocked_reason"] == "EFFECT_UNKNOWN"
    receiver = Receiver(kernel.settings.receiver)
    [proof] = receiver.receipts(attempt["intent_id"])
    reconcile(kernel, run_id, proof)
    assert kernel.row("tasks", old)["data"]["state"] == "cancelled"
    assert kernel.row("runs", run_id)["data"]["state"] == "unknown"
    assert receiver.receipts(attempt["intent_id"]) == [proof]


def test_t13_manual_block_must_not_be_undone_by_approval(kernel):
    w, gateway, action = prepare(kernel)
    approval = propose(kernel, w, action)
    [task] = kernel.rows("tasks")
    kernel.command(
        "task.control",
        {"task_id": task["id"], "action": "block", "reason": "wait for owner"},
        task["version"],
    )
    approve(kernel, approval)
    assert not w.schedule()
    held = kernel.row("tasks", task["id"])
    assert held["data"]["blocked_reason"] == "MANUAL_BLOCK"
    kernel.command(
        "task.control",
        {"task_id": task["id"], "action": "retry", "reason": "resume manually"},
        held["version"],
    )
    assert gateway_claim(kernel, w, gateway)


def test_t10_cross_project_cases_and_evidence_remain_independent(kernel):
    from closure import effects, execution, knowledge
    from closure.core import DomainError, ref
    from closure.simulator import Receiver

    from tests.support import World, task, worker

    first, gateway, copy = prepare(kernel)
    approval = propose(kernel, first, copy)
    approve(kernel, approval)
    one = gateway_claim(kernel, first, gateway)
    # Both dispatches start before either unknown charge is discovered.
    with pytest.raises(ConnectionError):
        effects.dispatch(kernel, one, "crash_after_receive")

    project = kernel.command("project.create", {"mission_id": first.mission, "name": "second scope"})[
        "resource"
    ]["id"]
    spec = first.spec | {"context_scope_ids": [project], "tool_ids": [copy["tool_id"]]}
    agent = kernel.command("agent.create", {"project_id": project, "spec": spec, "allocations": []})[
        "resource"
    ]["id"]
    for cap, actions in [
        (first.runtime, ["runtime.execute"]),
        (first.policy, ["context.read", "artifact.read"]),
        (copy["tool_id"], ["tool.invoke"]),
    ]:
        kernel.command(
            "grant.configure",
            {
                "grant_id": None,
                "action": "grant",
                "principal_id": agent,
                "scope": {"kind": "project", "id": project},
                "expires_at": None,
                "capability_id": cap,
                "actions": actions,
            },
        )
    second = World(
        kernel=kernel, mission=first.mission, project=project, agent=agent, runtime=first.runtime
    )
    second.worker, second.w, second.worker_token = worker(kernel, project, first.runtime)
    _, gateway, _ = worker(kernel, project, first.runtime, gateway=True)
    material = kernel.atomic(
        lambda tx: knowledge.upload(
            tx, {"mime": "text/plain", "source": "another", "project_id": project, "data_base64": "YWJj"}
        ),
        actor=kernel.owner,
    )
    source = ref(kernel.row("artifacts", material["id"]))
    second.graph([task("A", required_inputs=[source], required_tool_ids=[copy["tool_id"]])])
    copy = copy | {"params": {"copies": 1, "artifact_version": source | {"sha256": material["sha256"]}}}
    other = propose(kernel, second, copy)
    approve(kernel, other)
    two = gateway_claim(kernel, second, gateway)
    effects.dispatch(kernel, two, "lost_receipt")
    clock = kernel.settings.clock()
    kernel.settings.clock = lambda: clock + timedelta(seconds=91)
    kernel.atomic(execution.sweep)
    receiver = Receiver(kernel.settings.receiver)
    [proof] = receiver.receipts(approval["data"]["intent_id"])
    [foreign] = receiver.receipts(other["data"]["intent_id"])
    first_case = kernel.row("reconciliations", kernel.row("runs", one)["data"]["case_id"])
    untouched = kernel.row("reconciliations", kernel.row("runs", two)["data"]["case_id"])
    [attempt] = first_case["data"]["items"]
    [another] = untouched["data"]["items"]
    entry = {
        "intent_id": attempt["intent_id"],
        "attempt_id": attempt["id"],
        "outcome": "effect_confirmed",
        "expected_version": attempt["version"],
        "evidence": [proof],
        "reason": "review only the first project",
    }
    for items in [
        [entry, entry],
        [entry | {"evidence": [foreign]}],
        [entry | {"attempt_id": another["id"]}],
    ]:
        with pytest.raises(DomainError):
            kernel.command(
                "run.reconcile",
                {
                    "case_id": first_case["id"],
                    "run_id": one,
                    "items": items,
                    "request_reapproval": [],
                },
                first_case["version"],
            )
    reconcile(kernel, one, proof)
    assert untouched == kernel.row("reconciliations", untouched["id"])
    assert untouched["data"]["unresolved"] == 1
    assert calls(kernel)["reserved"] == calls(kernel)["unsettled"] == 2
