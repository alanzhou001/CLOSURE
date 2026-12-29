"""T03. Exercise the command matrix through the actual HTTP adapter and independent PG schemas."""

import json
from copy import deepcopy
from datetime import timedelta

import pytest
from closure import budget, effects, execution, knowledge, verification
from closure.api import create_app
from closure.contract import MATRIX, ROOT, check
from closure.core import SYSTEM, ref, stamp, uid
from closure.simulator import Receiver
from fastapi.testclient import TestClient

from tests.support import task, world
from tests.test_api import pair
from tests.test_domain_transactions import accepted, deliver, graph, propose, review_for
from tests.test_runtime_effects import approve, gateway_claim, prepare
from tests.test_runtime_effects import propose as propose_action

EXAMPLES = {
    row["name"]: row
    for row in json.loads((ROOT / "examples/schema-cases.json").read_text())
    if row["definition"] == "Command"
}
OWNER_M1 = [
    name
    for name, rule in MATRIX.items()
    if "ownerSession" in rule["principals"] and rule["min_phase"] == "M1"
]
RUN_M1 = [name for name, rule in MATRIX.items() if "runToken" in rule["principals"]]


def sample(name):
    return deepcopy(EXAMPLES["accept/" + name]["data"])


def owner(kernel):
    client = pair(kernel)
    client.headers["X-CSRF-Token"] = client.get("session/csrf").json()["csrf_token"]
    return client


def bearer(kernel, token):
    return TestClient(
        create_app(kernel),
        base_url=kernel.settings.origin + "/api/v1/",
        headers={"X-Closure-Contract": "1.6.0", "Authorization": "Bearer " + token},
    )


def post(client, body, route="commands", key=None):
    return client.post(route, json=body, headers={"Idempotency-Key": key or uid()})


def check_error(response, status, code):
    assert response.status_code == status, response.text
    assert check("Error", response.json())["code"] == code


def exchange(worker, w):
    assert len(w.schedule()) == 1
    response = post(worker, {"runtime_ids": [w.runtime]}, "worker/claim")
    assert response.status_code == 200, response.text
    claim = response.json()["lease"]
    assert claim
    result = worker.post("worker/exchange", json={"claim_id": claim["claim_id"]})
    assert result.status_code == 200, result.text
    return result.json()


def narrow(kernel, w):
    grant = next(g for g in kernel.rows("grants") if g["data"]["capability_id"] == w.policy)
    payload = {k: grant["data"][k] for k in ("scope", "principal_id", "capability_id", "expires_at")}
    permitted = [a for a in grant["data"]["actions"] if a not in MATRIX]
    kernel.command(
        "grant.configure",
        payload | {"grant_id": grant["id"], "action": "grant", "actions": permitted},
        grant["version"],
    )


def test_t03_every_command_has_a_positive_and_negative_wire_case():
    assert len(MATRIX) == 72
    assert set(MATRIX) == {name.split("/", 1)[1] for name in EXAMPLES if name.startswith("accept/")}
    assert set(MATRIX) == {name.split("/", 1)[1] for name in EXAMPLES if name.startswith("reject/")}
    assert set(MATRIX) - set(OWNER_M1) == {
        "task.delegate",
        "schedule.create",
        "schedule.revise",
        "schedule.state",
        "identity.create",
        "identity.revise",
        "space.contact",
        "participation.bind",
        "participation.revoke",
        "conversation.open",
        "conversation.draft",
        "conversation.handoff",
        "turn.request",
        "turn.cancel",
        "connection.register",
        "connection.probe",
        "connection.revoke",
        "identity.route",
        "account.configure",
        "connection.configure",
        "intake.open",
        "proposal.create",
        "intake.save",
        "proposal.submit",
        "intake.plan",
        "intake.cancel",
        "proposal.return",
        "proposal.expire",
        "proposal.approve_apply",
        "delivery.decide",
        "mandate.configure",
        "participation.role",
        "participation.reader",
        "facet.index",
        "disclosure.grant",
        "disclosure.revoke",
        "retrieval.freeze",
        "recipe.propose",
        "recipe.check",
        "recipe.rollback",
        "recipe.license",
        "recipe.invoke",
        "signal.consult",
        "signal.decide",
    }
    assert set(RUN_M1) == {
        "agent.create",
        "team.create",
        "team.member",
        "graph.revise",
        "message.send",
        "knowledge.propose",
        "task.delegate",
    }
    internal = {name for name, rule in MATRIX.items() if "internalVerifier" in rule["principals"]}
    assert internal == {"review.submit", "knowledge.review"}
    for rule in MATRIX.values():
        assert set(rule["principals"]) <= {"ownerSession", "runToken", "internalVerifier"}


@pytest.mark.parametrize("name", list(MATRIX))
def test_t03_http_matrix_denies_worker_and_active_ungranted_run(kernel, name):
    w = world(kernel)
    narrow(kernel, w)
    original = task("limited", assigned_agent_id=w.agent)
    w.graph([original])
    body = sample(name)
    rule = MATRIX[name]
    with bearer(kernel, w.worker_token) as worker, owner(kernel) as user:
        credential = exchange(worker, w)
        assert not set(credential["allowed_actions"]).intersection(MATRIX)
        with bearer(kernel, credential["run_token"]) as run:
            lease = run.get("worker/lease")
            assert lease.status_code == 200
            if name == "task.delegate":
                body["payload"]["parent_task_id"] = lease.json()["task_id"]
                body["expected_version"] = lease.json()["task_version"]
            elif name in RUN_M1:
                target = bind_run_example(kernel, w, lease.json(), run, original, name, body["payload"])
                if target:
                    body["expected_version"] = target["version"]
            before = kernel.events()
            for route in ("preview", "commands"):
                check_error(post(worker, body, route), 403, "SCOPE_DENIED")
                check_error(post(run, body, route), 403, "SCOPE_DENIED")
                if "ownerSession" not in rule["principals"]:
                    check_error(post(user, body, route), 403, "SCOPE_DENIED")
                elif rule["min_phase"] != "M1":
                    check_error(post(user, body, route), 501, "FEATURE_DISABLED")
                elif "mode" in body["payload"]:
                    live = body | {"payload": body["payload"] | {"mode": "live"}}
                    check_error(post(user, live, route), 501, "FEATURE_DISABLED")
            for case in EXAMPLES.values():
                if case["valid"] or case["data"]["type"] != name:
                    continue
                rejected = post(user, case["data"])
                check_error(rejected, 422, "INVALID_INPUT")
                assert case["error"]["pointer"] in {
                    issue["pointer"] for issue in rejected.json()["issues"]
                }, case["name"]
            assert kernel.events() == before
            assert kernel.row("runs", credential["run_id"])["data"]["state"] == "running"
            assert not kernel.rows("schedules")


def effect_example(kernel, name, payload):
    w, gateway, action = prepare(kernel)
    pending = propose_action(kernel, w, action)
    if name == "approval.resolve":
        payload.update(approval_id=pending["id"], action_digest=pending["data"]["action_digest"])
        return pending
    approve(kernel, pending)
    if name == "approval.revoke":
        payload["approval_id"] = pending["id"]
        return kernel.row("approvals", pending["id"])
    run_id = gateway_claim(kernel, w, gateway)
    effects.dispatch(kernel, run_id, fault="lost_receipt")
    case = kernel.row("reconciliations", kernel.row("runs", run_id)["data"]["case_id"])
    [attempt] = case["data"]["items"]
    [receipt] = Receiver(kernel.settings.receiver).receipts(attempt["intent_id"])
    payload.update(case_id=case["id"], run_id=run_id)
    payload["items"][0].update(
        intent_id=attempt["intent_id"],
        attempt_id=attempt["id"],
        expected_version=attempt["version"],
        evidence=[receipt],
    )
    return case


def receipt_example(kernel, w, payload):
    w.graph([task("metered")])
    [run] = w.schedule()
    w.claim()
    charge = kernel.atomic(lambda tx: budget.begin(tx, run["id"], "missing-receipt"))
    kernel.atomic(lambda tx: budget.settle(tx, charge, None))
    kernel.atomic(lambda tx: execution.stop(tx, tx.get("runs", run["id"]), "unknown-meter"))
    [reservation] = kernel.rows("reservations")
    material = propose(kernel, w.project, "v1")["provenance"][0]
    proof = kernel.atomic(lambda tx: knowledge.evidence(tx, material))
    payload.update(
        reservation_id=reservation["id"],
        detail_id=reservation["data"]["details"][0]["id"],
        unit="calls",
        outcome="capped",
        amount=1,
        evidence=[proof],
    )
    return reservation


def team(kernel, w):
    ident = kernel.command("team.create", {"project_id": w.project, "name": "Group"})["resource"]["id"]
    return kernel.row("teams", ident)


def bind_owner_example(kernel, name, payload):
    """Replace placeholder IDs with real entities. Return the durable CAS target, if any."""
    if name in ("approval.resolve", "approval.revoke", "run.reconcile"):
        return effect_example(kernel, name, payload)
    w = world(kernel)
    for field in ("project_id", "agent_id", "space_id", "mission_id", "worker_id"):
        if field in payload:
            payload[field] = getattr(w, field.removesuffix("_id"))
    if "spec" in payload:
        payload["spec"].update(runtime_id=w.runtime, policy_id=w.policy, context_scope_ids=[w.project])
    if name == "entity.state":
        payload.update(resource={"kind": "space", "id": w.space}, state="paused")
        return kernel.row("spaces", w.space)
    if name == "team.member":
        group = team(kernel, w)
        payload["team_id"] = group["id"]
        return group
    if name == "agent.revise":
        return kernel.row("agents", w.agent)
    if name == "graph.revise":
        _, source = accepted(kernel, w.project)
        payload["add_tasks"][0]["required_inputs"] = [source]
        return kernel.row("projects", w.project)
    if name == "task.control":
        payload["task_id"] = w.graph([task("new")])["new"]
        return kernel.row("tasks", payload["task_id"])
    if name == "message.send":
        payload["recipient_id"] = w.agent
    if name == "knowledge.propose":
        payload.update(propose(kernel, w.project, "v1"))
    if name == "knowledge.review":
        w.graph([task("author")])
        [run] = w.schedule()
        _, author = w.claim()
        proposal = sample("knowledge.propose")["payload"]
        proposal.update(project_id=w.project, provenance=[ref(kernel.row("runs", run["id"]))])
        item_id = kernel.command("knowledge.propose", proposal, actor=author)["resource"]["id"]
        item = kernel.row("knowledge", item_id)
        payload["version_id"] = item["data"]["revision_refs"][-1]["id"]
        return item
    if name == "review.submit":
        w.graph([task("human", criteria=["Manual inspection"])])
        deliver(kernel, w, b"report for owner", "text/plain")
        assert kernel.atomic(verification.autocheck) == 1
        [manual] = [r for r in kernel.rows("reviews") if r["data"]["status"] == "pending"]
        assert manual["data"]["reviewer_kind"] == "human"
        payload.update(review_for(manual))
        return manual
    if name == "system.pause":
        return kernel.row("system", SYSTEM)
    if name == "capability.configure":
        payload["config_ref"] = "fake.runtime"
    if name == "budget.configure":
        payload["scope"]["id"] = w.project
        payload["parent_id"] = w.account
    if name == "grant.configure":
        payload.update(
            principal_id=w.agent, scope={"kind": "agent", "id": w.agent}, capability_id=w.policy
        )
    if name == "mission.revise":
        return kernel.row("missions", w.mission)
    if name == "project.revise":
        return kernel.row("projects", w.project)
    if name == "scope.steward":
        payload.update(scope_id=w.space, agent_id=w.agent)
        return kernel.row("spaces", w.space)
    if name == "worker.register":
        payload.update(
            project_ids=[w.project],
            runtime_ids=[w.runtime],
            expires_at=stamp(kernel.settings.clock() + timedelta(days=2)),
        )
    if name == "worker.revoke":
        return kernel.row("workers", w.worker)
    if name == "knowledge.share":
        other = kernel.command("project.create", {"mission_id": w.mission, "name": "Other"})
        item, version = accepted(kernel, w.project)
        payload.update(version_id=version["id"], target_project_id=other["resource"]["id"])
        return kernel.row("knowledge", item)
    if name == "budget.reconcile":
        return receipt_example(kernel, w, payload)
    return None


def preview_commit(kernel, client, body, target, *, replay=True, key=None):
    before = kernel.events()
    if target is not None:
        stale = body | {"expected_version": target["version"] + 1}
        for route in ("commands", "preview"):
            check_error(post(client, stale, route), 409, "STALE_VERSION")
    preview = post(client, body, "preview")
    assert preview.status_code == 200, preview.text
    assert check("Preview", preview.json())["valid"]
    assert before == kernel.events()
    key = key or uid()
    response = post(client, body, key=key)
    assert response.status_code == 200, response.text
    receipt = check("CommandResult", response.json())
    after = kernel.events()
    assert len(after) > len(before)
    assert receipt["cursor"] == after[-1]["seq"]
    assert receipt["changed_refs"] and receipt["resource"]["version"] == receipt["version"]
    if target:
        assert receipt["resource"]["id"] == target["id"]
        assert receipt["version"] == target["version"] + 1
    if replay:
        again = post(client, body, key=key)
        assert again.status_code == 200 and again.json() == receipt
        assert kernel.events() == after
    return receipt


@pytest.mark.parametrize("name", OWNER_M1)
def test_t03_owner_can_preview_commit_and_replay_authorized_command(kernel, name):
    body = sample(name)
    target = bind_owner_example(kernel, name, body["payload"])
    rule = MATRIX[name]["version_rule"]
    assert (target is None) == (rule in ("create", "upsert"))
    if target:
        body["expected_version"] = target["version"]
    with owner(kernel) as client:
        preview_commit(kernel, client, body, target)


def bind_run_example(kernel, w, lease, run, original, name, payload):
    if "project_id" in payload:
        payload["project_id"] = w.project
    if name == "team.member":
        group = team(kernel, w)
        payload.update(team_id=group["id"], agent_id=w.agent)
        return group
    if name == "agent.create":
        payload.update(
            spec=w.spec | {"name": "bounded child"}, allocations=[{"unit": "calls", "amount": 1}]
        )
    elif name == "message.send":
        payload["recipient_id"] = w.agent
    elif name == "graph.revise":
        change, _ = graph(kernel, w.project, tasks=[task("planned")], remove_task_ids=[lease["task_id"]])
        payload.update(change)
        return kernel.row("projects", w.project)
    elif name == "knowledge.propose":
        payload["provenance"] = [ref(kernel.row("runs", lease["run_id"]))]
    elif name == "task.delegate":
        create = sample("agent.create")
        create["payload"].update(
            project_id=w.project, spec=w.spec | {"name": "delegate"}, allocations=payload["allocations"]
        )
        response = post(run, create)
        assert response.status_code == 200, response.text
        child = response.json()["resource"]["id"]
        payload.update(
            parent_task_id=lease["task_id"],
            base_revision=lease["graph_revision"],
            criteria_version=lease["criteria_version"],
            assignment=child,
            child_spec=task("C", assigned_agent_id=child),
            resume_spec=original | {"client_ref": "P2", "supersedes_id": lease["task_id"]},
        )
        return kernel.row("tasks", lease["task_id"])
    return None


@pytest.mark.parametrize("name", RUN_M1)
def test_t03_authorized_run_and_lost_authority(kernel, name):
    w = world(kernel)
    original = task("P", assigned_agent_id=w.agent)
    tid = w.graph([original])["P"]
    if name == "graph.revise":
        kernel.command(
            "grant.configure",
            {
                "action": "grant",
                "grant_id": None,
                "principal_id": w.agent,
                "scope": {"kind": "task", "id": tid},
                "capability_id": w.policy,
                "actions": ["graph.revise"],
                "expires_at": None,
            },
        )
    with bearer(kernel, w.worker_token) as worker:
        credential = exchange(worker, w)
        assert name in credential["allowed_actions"]
        with bearer(kernel, credential["run_token"]) as run:
            lease = run.get("worker/lease").json()
            body = sample(name)
            target = bind_run_example(kernel, w, lease, run, original, name, body["payload"])
            if target:
                body["expected_version"] = target["version"]
            terminal = name in ("graph.revise", "task.delegate")
            key = uid()
            receipt = preview_commit(kernel, run, body, target, replay=not terminal, key=key)
            confirmation = worker.get("worker/receipts/" + key)
            assert confirmation.status_code == 200, confirmation.text
            assert confirmation.json() == {
                "command_id": receipt["command_id"],
                "cursor": receipt["cursor"],
                "status": "committed",
            }
            if terminal:
                assert kernel.row("runs", lease["run_id"])["data"]["state"] in ("yielded", "cancelled")
            else:
                current = kernel.row("workers", w.worker)
                kernel.command(
                    "worker.revoke", {"worker_id": w.worker, "reason": "end test"}, current["version"]
                )
            before = kernel.events()
            for route in ("preview", "commands"):
                denied = post(run, body, route, key=key)
                assert denied.status_code in (401, 409), denied.text
            assert kernel.events() == before


@pytest.mark.parametrize(
    "name", [name for name, rule in MATRIX.items() if rule["version_rule"] == "upsert"]
)
def test_t03_versioned_upsert_requires_matching_current_resource(kernel, name, tmp_path, monkeypatch):
    body = sample(name)
    if name == "mandate.configure":
        from tests.test_m4_identity import bind, identity
        from tests.test_mandates import lead

        kernel.settings.m4 = True
        w = world(kernel)
        person = identity(kernel)
        bind(kernel, person, w)
        body["payload"] = lead(w, person)
    elif name == "recipe.license":
        from tests.test_recipes import delivered
        from tests.test_teamwork import decide

        actor, _, person, w, _, _, record, tid, _, columns = delivered(kernel, tmp_path, monkeypatch)
        decide(kernel, actor, record)
        request = dict(
            task_id=tid, previous_id=None, name="分组核对", description="核对单位", columns=columns
        )
        recipe = kernel.command("recipe.propose", request, kernel.row("tasks", tid)["version"], actor)[
            "resource"
        ]["id"]
        kernel.command("recipe.check", dict(recipe_id=recipe), 1, actor)
        body["payload"] = dict(
            recipe_id=recipe, project_id=w.project, identity_id=person, permission="read"
        )
    elif name in {"account.configure", "connection.configure"}:
        from closure.model_access import Vault
        from tests.test_m4_model_access import allowance, models, settings

        if name == "account.configure":
            kernel.settings.m4 = True
            kernel.settings.models = Vault(tmp_path.resolve() / "keys")
            body["payload"] = allowance(kernel)
        else:
            _, _, handles = models(kernel, tmp_path)
            body["payload"] = settings(kernel, handles)
    else:
        assert bind_owner_example(kernel, name, body["payload"]) is None
    with owner(kernel) as user:
        receipt = preview_commit(kernel, user, body, None)
        ident = receipt["resource"]["id"]
        if name == "mandate.configure":
            target = kernel.row("mandates", ident)
            body["payload"].update(weight=3)
        elif name == "recipe.license":
            target = kernel.row("licenses", ident)
            body["payload"].update(permission="execute")
        elif name == "account.configure":
            target = kernel.row("model_accounts", ident)
            body["payload"].update(max_calls=24)
        elif name == "connection.configure":
            target = kernel.row("connections", ident)
            body["payload"].update(connection_id=ident, alias="updated")
        elif name == "capability.configure":
            target = kernel.row("capabilities", ident)
            body["payload"].update(capability_id=ident, enabled=False)
        elif name == "grant.configure":
            target = kernel.row("grants", ident)
            body = deepcopy(EXAMPLES["revoke-grant"]["data"])
            body["payload"]["grant_id"] = ident
        elif name == "budget.configure":
            target = kernel.row("budgets", ident)
            body["payload"].update(account_id=ident, limit_amount=20)
        else:
            target = kernel.row("knowledge", ident)
            body = deepcopy(EXAMPLES["update-knowledge"]["data"])
            body["payload"].update(
                project_id=target["data"]["project_id"],
                base_revision=0,
                provenance=[ref(kernel.rows("artifacts")[0])],
            )
            body["payload"].update(item_id=ident, body="An edited proposal")
        check_error(post(user, body | {"expected_version": None}), 422, "INVALID_INPUT")
        body["expected_version"] = target["version"]
        preview_commit(kernel, user, body, target)


def test_t03_emergency_stop_needs_no_version_but_resume_checks_it(kernel):
    with owner(kernel) as user:
        stop = deepcopy(EXAMPLES["emergency-stop"]["data"])
        preview_commit(kernel, user, stop, None)
        target = kernel.row("system", SYSTEM)
        assert target["data"]["paused"]
        resume = stop | {"payload": {"paused": False, "reason": "resume"}}
        check_error(post(user, resume), 422, "INVALID_INPUT")
        resume["expected_version"] = target["version"]
        preview_commit(kernel, user, resume, target)
        assert not kernel.row("system", SYSTEM)["data"]["paused"]
