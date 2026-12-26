"""Independent M1-10b acceptance probes for interactions across the service boundaries."""

import json
from datetime import timedelta

import pytest
from closure import local, verification
from closure.core import DomainError, ref, uid

from tests.support import task, world
from tests.test_api import pair, write
from tests.test_domain_transactions import accepted, deliver, graph, other_world, revision


def test_t06_agent_private_write_never_discloses_body_in_owner_read_models(kernel):
    w = world(kernel)
    w.graph([task("private")])
    [queued] = w.schedule()
    _, actor = w.claim()
    secret = "This is a private draft " + uid()
    item = kernel.command(
        "knowledge.propose",
        {
            "project_id": w.project,
            "visibility": "agent_private",
            "item_id": None,
            "base_revision": 0,
            "body": secret,
            "provenance": [ref(kernel.row("runs", queued["id"]))],
        },
        actor=actor,
    )["resource"]["id"]
    version = kernel.row("knowledge", item)["data"]["revision_refs"][0]["id"]
    assert kernel.row("knowledge_versions", version)["data"]["body"] == secret
    assert secret not in json.dumps(kernel.events())
    with pair(kernel) as client:
        for path in (
            "snapshot?limit=200",
            "resources/knowledge_versions",
            "resources/knowledge_versions/" + version,
        ):
            result = client.get(path)
            assert result.status_code in (200, 403, 404)
            assert secret not in result.text, path


def test_t15_export_cannot_move_from_one_project_view_to_another(kernel, tmp_path):
    w = world(kernel)
    other = other_world(kernel, w)
    other.graph([task("private-to-other-scope")])
    deliver(kernel, other, b"frozen candidate", "text/plain")
    assert kernel.atomic(verification.autocheck) == 1
    with pair(kernel) as client:
        view = client.get("snapshot", params={"project_id": w.project}).json()
        destination = tmp_path / "illegal"
        request = {
            "origin": kernel.settings.origin,
            "action": "export",
            "session": client.cookies["closure_session"],
            "projects": [other.project],
            "cursor": view["as_of_cursor"],
            "view_id": view["view_id"],
            "destination": str(destination),
        }
        with pytest.raises(DomainError):
            local.handle(kernel, request)
        assert not destination.exists()


def test_t07_no_second_attempt_by_releasing_mapping_then_readding_identical_input(kernel):
    w = world(kernel)
    _, source = accepted(kernel, w.project)
    spec = task("A", criteria=["计算正确"], required_inputs=[source], max_attempts=1)
    target = w.graph([spec], mappings={"calculation": ["A"]})["A"]
    deliver(kernel, w, {"n": 4, "mean": 100.0, "sum": 20})
    assert kernel.atomic(verification.autocheck) == 1
    assert kernel.row("tasks", target)["data"]["state"] == "failed"
    patch, expected = graph(kernel, w.project, remove_task_ids=[target], mappings={"calculation": []})
    assert kernel.command("graph.revise", patch, expected, preview=True)["valid"]
    kernel.command("graph.revise", patch, expected)
    with pytest.raises(DomainError) as exc:
        w.graph([spec | {"client_ref": "renamed"}], mappings={"calculation": ["renamed"]})
    assert exc.value.status in (409, 422)
    resumed = w.graph(
        [spec | {"client_ref": "restored", "supersedes_id": target}],
        mappings={"calculation": ["restored"]},
    )["restored"]
    current = kernel.row("tasks", resumed)
    assert current["data"]["execution_rounds"] == 1
    assert current["meta"]["lineage_id"] == kernel.row("tasks", target)["meta"]["lineage_id"]
    assert not w.schedule()
    assert len(kernel.rows("runs")) == 1


def test_t07_retracted_graph_node_cannot_contribute_artifact_to_new_input(kernel):
    w = world(kernel)
    original = w.graph([task("original")])["original"]
    review = deliver(kernel, w, b"previous edition", "text/plain")
    assert kernel.atomic(verification.autocheck) == 1
    [output] = kernel.row("runs", review["data"]["request"]["target_run_id"])["data"]["result_refs"]
    kernel.command("graph.revise", *graph(kernel, w.project, remove_task_ids=[original]))
    with pytest.raises(DomainError) as exc:
        w.graph([task("next", required_inputs=[output])])
    assert exc.value.status in (403, 404, 409, 422)
    assert not w.schedule()


def test_t03_future_phase_control_paths_never_write(kernel):
    w = world(kernel)
    with pair(kernel) as owner:
        owner.headers["X-CSRF-Token"] = owner.get("session/csrf").json()["csrf_token"]
        body = {
            "project_id": w.project,
            "cron": "0 0 * * *",
            "timezone": "UTC",
            "misfire_policy": "skip",
            "template_task_id": uid(),
            "template_version": 1,
            "enabled": True,
        }
        schedule_id = uid()
        before = kernel.events()
        for name, payload, version in (
            ("schedule.create", body, None),
            ("schedule.revise", body | {"schedule_id": schedule_id}, 1),
            ("schedule.state", {"schedule_id": schedule_id, "enabled": False, "reason": "pause"}, 1),
        ):
            response = write(owner, name, payload, version)
            assert response.status_code == 501, response.text
            assert response.json()["code"] == "FEATURE_DISABLED"
        assert not kernel.rows("schedules")
        assert not kernel.rows("occurrences")
        assert kernel.events() == before


@pytest.mark.parametrize("transitive", [False, True])
def test_t06_shared_read_expiry_excludes_past_acceptance_on_first_owner_read(kernel, transitive):
    w = world(kernel)
    other = other_world(kernel, w)
    kernel.command(
        "mission.revise",
        *revision(kernel, w.mission, [{"key": "calculation", "text": "artifact.nonempty"}]),
    )
    item, version = accepted(kernel, w.project)
    now = kernel.settings.clock()
    deadline = now + timedelta(seconds=120)
    kernel.command(
        "knowledge.share",
        {
            "version_id": version["id"],
            "target_project_id": other.project,
            "action": "share",
            "expires_at": deadline.isoformat().replace("+00:00", "Z"),
            "purpose": "monitor expiry",
        },
        kernel.row("knowledge", item)["version"],
    )
    tasks = [task("check", required_inputs=[version])]
    if transitive:
        tasks.append(task("downstream"))
    other.graph(
        tasks,
        edges=[("check", "downstream")] if transitive else [],
        mappings={"calculation": ["downstream" if transitive else "check"]},
    )
    # The shared version conveys its body, without authorization over the source CSV file.
    pending = deliver(kernel, other, {"n": 4, "sum": 20, "mean": 5.0})
    assert pending["data"]["request"]["evidence"]
    kernel.atomic(verification.autocheck)
    assert kernel.row("reviews", pending["id"])["data"]["status"] == "pass"
    if transitive:
        deliver(kernel, other, b"verifiable downstream", "text/plain")
        assert kernel.atomic(verification.autocheck) == 1
    assert kernel.row("missions", w.mission)["data"]["accepted_keys"] == ["calculation"]
    with pair(kernel) as owner:
        before = kernel.events()
        kernel.settings.clock = lambda: deadline
        projection = owner.get("resources/missions/" + w.mission).json()["data"]
        assert not projection["accepted_keys"] and not projection["complete"]
        assert kernel.events() == before


@pytest.mark.parametrize("cause", ["scope", "grant", "size"])
def test_t06_context_is_checked_before_any_run_or_cost_reservation(kernel, cause):
    w = world(kernel)
    _, source = accepted(kernel, w.project)
    if cause == "scope":
        kernel.command(
            "agent.revise",
            {"agent_id": w.agent, "spec": w.spec | {"context_scope_ids": []}},
            kernel.row("agents", w.agent)["version"],
        )
    if cause == "grant":
        grant = next(g for g in kernel.rows("grants") if g["data"]["capability_id"] == w.policy)
        permissions = {
            k: grant["data"][k] for k in ("principal_id", "scope", "capability_id", "expires_at")
        }
        updated = [a for a in grant["data"]["actions"] if a != "context.read"]
        kernel.command(
            "grant.configure",
            permissions | {"action": "grant", "grant_id": grant["id"], "actions": updated},
            grant["version"],
        )
    checks = ["x" * 8192 for _ in range(25)] if cause == "size" else ["artifact.nonempty"]
    ids = w.graph([task("bound", criteria=checks, required_inputs=[source])])
    queued = w.schedule()
    assert len(queued) == 0
    assert not kernel.rows("runs") and not kernel.rows("reservations")
    decision = kernel.rows("decisions")[0]["data"]
    assert decision["chosen"] is None
    assert decision["candidates"][0]["exclusion_reasons"]
    assert kernel.row("tasks", ids["bound"])["data"]["execution_rounds"] == 0


def test_t13_poll_can_restart_but_does_not_plan_the_same_denial_twice(kernel):
    from closure import planning
    from closure.kernel import Kernel

    w = world(kernel)
    kernel.command(
        "agent.revise",
        {"agent_id": w.agent, "spec": w.spec | {"context_scope_ids": []}},
        kernel.row("agents", w.agent)["version"],
    )
    _, source = accepted(kernel, w.project)
    tid = w.graph([task("missing", required_inputs=[source])])["missing"]
    assert len(w.schedule()) == 0
    assert kernel.atomic(planning.poll) == 1
    first = kernel.row("tasks", tid)
    assert first["data"]["iteration"] == 1
    assert first["data"]["execution_rounds"] == 0
    [planning_record] = kernel.rows("_planning_rounds")
    assert planning_record["data"]["closed"]
    restarted = Kernel(kernel.engine, kernel.settings)
    assert restarted.atomic(planning.poll) == 0
    assert restarted.row("tasks", tid) == first
    assert len(w.schedule()) == 0
    assert restarted.atomic(planning.poll) == 0
    assert len(kernel.rows("_planning_rounds")) == len(kernel.rows("decisions")) == 1


def test_t13_a_real_blocker_resolves_only_once_in_its_open_planning_round(kernel):
    from closure import planning

    w = world(kernel)
    tid = w.graph([task("waiting")])["waiting"]

    def control(action):
        kernel.command(
            "task.control",
            {"task_id": tid, "action": action, "reason": "operator"},
            kernel.row("tasks", tid)["version"],
        )

    control("block")
    old = kernel.atomic(lambda tx: planning.round_for(tx, tx.get("tasks", tid), "baseline"))
    assert old["data"]["streak"] == 1
    current = kernel.atomic(lambda tx: planning.begin(tx, tx.get("tasks", tid), "resolving"))
    control("retry")
    deliver(kernel, w, b"actual new evidence", "text/plain")
    assert kernel.atomic(verification.autocheck) == 1

    def settle(tx):
        return planning.settle(tx, tx.get("_planning_rounds", current["id"]))

    final = kernel.atomic(settle)
    assert final["data"]["streak"] == 0
    assert kernel.atomic(settle) == final
    assert kernel.row("tasks", tid)["data"]["iteration"] == 2
    assert kernel.row("projects", w.project)["data"]["no_progress_count"] == 0
