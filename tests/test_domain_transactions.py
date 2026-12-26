"""T04/06/07/12/13/15. Only Kernel operations establish these PG scenarios."""

import base64
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Barrier

import pytest
from closure import budget, execution, goals, knowledge, planning, verification
from closure.core import SYSTEM, DomainError, ref, stamp, uid

from tests.support import task, world

CSV = Path(__file__).resolve().parents[1] / "examples" / "m1-reproduction"


def graph(kernel, project_id, *, tasks=(), mappings=None, edges=(), **changes):
    project = kernel.row("projects", project_id)
    mission = kernel.row("missions", project["data"]["mission_id"])
    payload = {
        "project_id": project_id,
        "base_revision": project["data"]["graph_revision"],
        "criteria_version": mission["data"]["criteria_version"],
        "add_tasks": list(tasks),
        "add_edges": list(edges),
        "remove_task_ids": [],
        "remove_edges": [],
        "mappings": [
            {"criterion_key": key, "targets": targets} for key, targets in (mappings or {}).items()
        ],
        "reason": "Independent regression case",
    }
    payload.update(changes)
    return payload, project["version"]


def propose(kernel, project, edition, item_id=None):
    source = (CSV / f"{edition}.csv").read_bytes()
    artifact = kernel.atomic(
        lambda tx: knowledge.upload(
            tx,
            {
                "mime": "text/csv",
                "project_id": project,
                "source": f"{edition}.csv",
                "data_base64": base64.b64encode(source).decode(),
            },
        ),
        kernel.owner,
    )
    item = kernel.row("knowledge", item_id) if item_id else None
    return {
        "project_id": project,
        "item_id": item_id,
        "base_revision": item["data"]["accepted_revision"] if item else 0,
        "visibility": "project",
        "body": source.decode(),
        "provenance": [{"kind": "artifact", "id": artifact["id"], "version": 1}],
    }


def pending(kernel, project, edition, item_id=None):
    payload = propose(kernel, project, edition, item_id)
    expected = kernel.row("knowledge", item_id)["version"] if item_id else None
    reply = kernel.command("knowledge.propose", payload, expected)
    item = kernel.row("knowledge", reply["resource"]["id"])
    return item["id"], item["data"]["revision_refs"][-1]


def accepted(kernel, project, edition="v1", item_id=None):
    item_id, version = pending(kernel, project, edition, item_id)
    assert kernel.atomic(lambda tx: verification.autocheck(tx, project)) >= 1
    assert kernel.row("knowledge", item_id)["data"]["head_accepted_id"] == version["id"]
    return item_id, version


def test_t06_owner_cannot_accept_own_knowledge_and_updates_serialize(kernel):
    w = world(kernel)
    item_id, version = pending(kernel, w.project, "v1")
    expected = kernel.row("knowledge", item_id)["version"]
    with pytest.raises(DomainError) as e:
        kernel.command(
            "knowledge.review",
            {
                "version_id": version["id"],
                "verdict": "accepted",
                "reason": "self",
            },
            expected,
        )
    assert e.value.status == 403
    assert kernel.row("knowledge", item_id)["data"]["accepted_revision"] == 0
    assert kernel.atomic(verification.autocheck) == 1

    payload = propose(kernel, w.project, "v2", item_id)
    expected = kernel.row("knowledge", item_id)["version"]
    barrier = Barrier(2)

    def race(_):
        barrier.wait(timeout=10)
        try:
            kernel.command("knowledge.propose", payload, expected)
            return 200
        except DomainError as exc:
            return exc.status

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(race, range(2))) == [200, 409]
    item = kernel.row("knowledge", item_id)
    assert item["data"]["head_accepted_id"] == version["id"]
    assert len(item["data"]["revision_refs"]) == 2


@pytest.mark.parametrize("expired", [False, True])
def test_t06_pinned_share_does_not_follow_new_head_or_resurrect(kernel, expired):
    w = world(kernel)
    target = kernel.command("project.create", {"mission_id": w.mission, "name": "Independent"})
    other = target["resource"]["id"]
    item, pinned = accepted(kernel, w.project)
    original = kernel.row("knowledge_versions", pinned["id"])["data"]["provenance"][0]

    deadline = kernel.settings.clock() + timedelta(seconds=60)

    def share(action, expires_at=None):
        return kernel.command(
            "knowledge.share",
            {
                "version_id": pinned["id"],
                "target_project_id": other,
                "action": action,
                "expires_at": expires_at,
                "purpose": "reproduction",
            },
            kernel.row("knowledge", item)["version"],
        )

    def attempt(material):
        return kernel.command(
            "graph.revise",
            *graph(
                kernel,
                other,
                tasks=[task("target", required_inputs=[material])],
            ),
        )

    with pytest.raises(DomainError):
        attempt(pinned)
    share("share", stamp(deadline) if expired else None)
    # A grant on the knowledge body cannot silently transfer the source file.
    with pytest.raises(DomainError):
        attempt(original)
    assigned = attempt(pinned)["id_map"]["target"]
    reader = kernel.command(
        "agent.create",
        {
            "project_id": other,
            "spec": w.spec | {"name": "reader", "context_scope_ids": [other]},
            "allocations": [],
        },
    )["resource"]["id"]
    kernel.command(
        "grant.configure",
        {
            "action": "grant",
            "grant_id": None,
            "principal_id": reader,
            "scope": {"kind": "project", "id": other},
            "capability_id": w.runtime,
            "actions": ["knowledge.read", "context.read", "runtime.execute"],
            "expires_at": None,
        },
    )
    snap = kernel.atomic(
        lambda tx: knowledge.snapshot(
            tx,
            tx.get("tasks", assigned),
            tx.get("agents", reader),
        )
    )

    def current():
        return kernel.atomic(lambda tx: knowledge.fresh(tx, tx.get("snapshots", snap["id"])))

    assert current()
    _, v2 = accepted(kernel, w.project, "v2", item)
    assert current()
    with pytest.raises(DomainError):
        attempt(v2)
    if expired:
        kernel.settings.hooks["before_guard"] = lambda: setattr(
            kernel.settings, "clock", lambda: deadline
        )
        with pytest.raises(DomainError) as exc:
            kernel.atomic(lambda tx: knowledge.guard_snapshot(tx, tx.get("snapshots", snap["id"])))
        assert exc.value.code == "SNAPSHOT_STALE"
        kernel.settings.hooks.clear()
    else:
        share("revoke")
    assert not current()
    share("share")
    assert not current()
    assert kernel.row("knowledge_versions", pinned["id"])["version"] == pinned["version"]


def test_t07_rejected_edits_do_not_move_revision_or_create_tasks(kernel):
    w = world(kernel)
    ids = w.graph([task("a"), task("b")], [("a", "b")])
    before = kernel.row("graphs", w.project)
    edge = {"from": {"task_id": ids["b"]}, "to": {"task_id": ids["a"]}}
    with pytest.raises(DomainError) as exc:
        kernel.command("graph.revise", *graph(kernel, w.project, edges=[edge]))
    assert exc.value.code == "GRAPH_CYCLE"
    invalid = [
        {"tasks": [task("x"), task("x")]},
        {"tasks": [task("x", new_input_confirmed=True)]},
        {"tasks": [task(f"n{i}") for i in range(99)]},
        {"remove_task_ids": [ids["a"]]},
        {"mappings": {"unknown": [{"task_id": ids["a"]}]}},
        {"mappings": {"calculation": []}},
    ]
    for change in invalid:
        with pytest.raises(DomainError):
            kernel.command("graph.revise", *graph(kernel, w.project, **change))
    assert kernel.row("graphs", w.project) == before
    assert len(kernel.rows("tasks")) == 2
    p, previous = graph(kernel, w.project, tasks=[task("pending")])
    kernel.command(
        "project.revise", {"project_id": w.project, "name": "Again", "reason": "CAS"}, previous
    )
    with pytest.raises(DomainError) as exc:
        kernel.command("graph.revise", p, previous)
    assert exc.value.status == 409
    assert kernel.row("graphs", w.project) == before


def test_t04_07_cross_project_obligations_survive_criteria_revision(kernel):
    w = world(kernel)
    second = kernel.command("project.create", {"mission_id": w.mission, "name": "Second"})
    projects = [w.project, second["resource"]["id"]]
    for project in projects:
        kernel.command(
            "graph.revise",
            *graph(
                kernel,
                project,
                tasks=[task("a")],
                mappings={"calculation": [{"client_ref": "a"}]},
            ),
        )
    mission = kernel.row("missions", w.mission)
    fields = mission["data"]
    kernel.command(
        "mission.revise",
        {
            "mission_id": w.mission,
            "objective": fields["objective"] + "!",
            "reason": "Revised",
            "acceptance": fields["acceptance"],
            "deadline": fields["deadline"],
        },
        mission["version"],
    )
    current = kernel.row("missions", w.mission)["data"]
    assert {r["project_id"] for r in current["obligations"] if r["status"] == "pending"} == set(projects)
    for project in projects:
        old = kernel.row("graphs", project)["data"]["nodes"][0]
        with pytest.raises(DomainError):
            kernel.command("graph.revise", *graph(kernel, project, remove_task_ids=[old]))
        kernel.command(
            "graph.revise", *graph(kernel, project, remove_task_ids=[old], mappings={"calculation": []})
        )
        assert kernel.row("graphs", project)["data"]["mappings"] == []
        current = kernel.row("missions", w.mission)["data"]
        assert "calculation" in current["unmapped_keys"]
        assert not current["complete"]
    assert all(o["status"] == "released" for o in current["obligations"])


def test_t13_planning_replay_and_no_progress_are_not_execution_attempts(kernel):
    w = world(kernel)
    ident = w.graph([task("plan")])["plan"]

    def round_for(trigger):
        return kernel.atomic(lambda tx: planning.round_for(tx, tx.get("tasks", ident), trigger))

    for num in range(3):
        first = round_for(f"trigger-{num}")
        assert round_for(f"trigger-{num}")["id"] == first["id"]
    project = kernel.row("projects", w.project)["data"]
    assert project["no_progress_count"] == 3
    assert project["stop_reason"] == "NO_PROGRESS"
    assert kernel.row("tasks", ident)["data"]["execution_rounds"] == 0
    with pytest.raises(DomainError) as exc:
        round_for("trigger-4")
    assert exc.value.code == "NO_PROGRESS"


def deliver(kernel, w, result, mime="application/json", claimed=None):
    if claimed is None:
        assert len(w.schedule()) == 1
        claimed = w.claim()
    lease, actor = claimed
    run_id = lease["run_id"]
    charge = kernel.atomic(lambda tx: budget.begin(tx, run_id, "business-call"))
    kernel.atomic(lambda tx: budget.settle(tx, charge, 1))
    body = result if isinstance(result, bytes) else json.dumps(result).encode()
    payload = {"run_id": run_id, "fence": lease["fence"]}
    uploaded = kernel.atomic(
        lambda tx: knowledge.upload(
            tx,
            payload | {"data_base64": base64.b64encode(body).decode(), "mime": mime},
            tx.get("runs", run_id),
        ),
        actor,
    )
    output = ref(kernel.row("artifacts", uploaded["id"]))
    payload["result"] = {
        "status": "succeeded",
        "output_refs": [output],
        "usage": [{"unit": "calls", "amount": 1}],
        "error_code": None,
    }
    kernel.atomic(lambda tx: execution.finish(tx, tx.get("runs", run_id), payload), actor)
    assert kernel.row("tasks", lease["task_id"])["data"]["state"] == "verifying"
    return next(r for r in kernel.rows("reviews") if r["data"]["request"]["target_run_id"] == run_id)


def review_for(review):
    request = review["data"]["request"]
    subject = {
        key: request[key]
        for key in (
            "review_id",
            "task_id",
            "target_run_id",
            "criteria_version",
            "snapshot_id",
            "manifest_hash",
        )
    }
    return subject | {
        "verdict": "pass",
        "reason": "Evidence checked independently",
        "checks": [
            {"key": c["key"], "evidence": request["evidence"]} for c in request["required_checks"]
        ],
        "evidence": request["evidence"],
    }


def test_t12_human_review_scope_disallows_cross_job_or_author(kernel):
    w = world(kernel)
    policy = kernel.row("capabilities", w.policy)
    kernel.command(
        "capability.configure",
        {
            "capability_id": w.policy,
            "alias": policy["data"]["alias"],
            "kind": "policy",
            "mode": "simulated",
            "config_ref": "human.review",
            "enabled": True,
        },
        policy["version"],
    )
    ids = w.graph([task("x", criteria=["Describe the evidence"])])
    unrelated = propose(kernel, w.project, "v1")["provenance"][0]
    pending_review = deliver(kernel, w, b"my report", "text/plain")
    submission = review_for(pending_review)
    review_id = pending_review["id"]

    def read(evidence):
        return kernel.atomic(
            lambda tx: knowledge.content(
                tx,
                evidence["kind"],
                evidence["id"],
                evidence["version"],
                review_id=review_id,
            ),
            kernel.owner,
        )

    artifact = submission["evidence"][0]
    assert read(artifact) == b"my report"
    with pytest.raises(DomainError):
        read(unrelated)
    with pytest.raises(DomainError):
        kernel.command(
            "review.submit", submission, pending_review["version"], actor={"id": w.agent, "role": "V"}
        )
    assert kernel.row("tasks", ids["x"])["data"]["state"] == "verifying"
    kernel.command("review.submit", submission, pending_review["version"])
    assert kernel.row("tasks", ids["x"])["data"]["state"] == "succeeded"
    with pytest.raises(DomainError):
        read(artifact)


def reproduction_graph(kernel, w, source, previous=None):
    old = previous or {}
    a = task(
        "A",
        criteria=["计算正确"],
        required_inputs=[source],
        max_attempts=2,
        assigned_agent_id=w.agent,
        supersedes_id=old.get("A"),
        new_input_confirmed=bool(old),
    )
    b = task(
        "B",
        criteria=["报告可追溯"],
        supersedes_id=old.get("B"),
        assigned_agent_id=w.agent,
        new_input_confirmed=bool(old),
    )
    body, version = graph(
        kernel,
        w.project,
        tasks=[a, b],
        mappings={"calculation": [{"client_ref": "A"}], "traceability": [{"client_ref": "B"}]},
        edges=[{"from": {"client_ref": "A"}, "to": {"client_ref": "B"}}],
        remove_task_ids=list(old.values()),
        remove_edges=[{"from": {"task_id": old["A"]}, "to": {"task_id": old["B"]}}] if old else [],
    )
    kernel.command("graph.revise", body, version, preview=True)
    assert kernel.row("projects", w.project)["version"] == version
    return kernel.command("graph.revise", body, version)["id_map"]


def test_t15_two_versions_one_wrong_answer_and_three_transitions(kernel):
    w = world(kernel, limit=10)
    item, v1 = accepted(kernel, w.project)
    first = reproduction_graph(kernel, w, v1)
    oracle = json.loads((CSV / "oracle.json").read_text())

    def progress():
        return sorted(kernel.row("missions", w.mission)["data"]["accepted_keys"])

    def verify(result, keys, mime="application/json"):
        review = deliver(kernel, w, result, mime)
        assert kernel.atomic(verification.autocheck) == 1
        assert progress() == keys
        return kernel.row("reviews", review["id"])["data"]["status"]

    assert verify(oracle["reject"][0]["A"], []) == "fail"
    assert kernel.row("tasks", first["A"])["data"]["state"] == "ready"
    assert verify(oracle["v1"]["A"], ["calculation"]) == "pass"
    both = ["calculation", "traceability"]
    assert verify(oracle["v1"]["B"].encode(), both, "text/plain") == "pass"
    _, v2 = pending(kernel, w.project, "v2", item)
    assert progress() == both
    assert kernel.atomic(verification.autocheck) == 1
    assert progress() == []
    assert all(kernel.row("tasks", t)["data"]["stale"] for t in first.values())
    second = reproduction_graph(kernel, w, v2, first)
    assert verify(oracle["v2"]["A"], ["calculation"]) == "pass"
    assert verify(oracle["v2"]["B"].encode(), both, "text/plain") == "pass"
    assert kernel.row("missions", w.mission)["data"]["complete"]
    assert kernel.row("tasks", first["A"])["data"]["execution_rounds"] == 2
    assert kernel.row("tasks", second["A"])["data"]["execution_rounds"] == 1
    global_account = next(
        row["data"] for row in kernel.rows("budgets") if row["data"]["scope"]["kind"] == "global"
    )
    assert (global_account["settled"], global_account["reserved"], global_account["unsettled"]) == (
        5,
        0,
        0,
    )


@pytest.mark.parametrize("review_first", [True, False])
def test_t15_actual_submission_order_and_superseded_evidence(kernel, review_first):
    w = world(kernel)
    item, v1 = accepted(kernel, w.project)
    first = reproduction_graph(kernel, w, v1)
    review = deliver(kernel, w, {"n": 4, "sum": 20, "mean": 5.0})
    request = review["data"]["request"]
    submission = review_for(review)
    actor = {"id": request["reviewer_id"], "role": "V"}
    if review_first:
        kernel.command("review.submit", submission, review["version"], actor=actor)
        assert kernel.row("missions", w.mission)["data"]["accepted_keys"] == ["calculation"]
        assert len(w.schedule()) == 1
    _, v2 = accepted(kernel, w.project, "v2", item)
    if not review_first:
        with pytest.raises(DomainError) as exc:
            kernel.command("review.submit", submission, review["version"], actor=actor)
        assert exc.value.status == 409
    verdict = kernel.row("reviews", review["id"])["data"]["status"]
    assert verdict == ("pass" if review_first else "superseded")
    assert kernel.row("missions", w.mission)["data"]["accepted_keys"] == []
    assert not any(r["data"]["state"] == "queued" for r in kernel.rows("runs"))
    reproduction_graph(kernel, w, v2, first)
    current = deliver(kernel, w, {"n": 4, "sum": 24, "mean": 6.0})
    wrong = review_for(current)
    old_input = next(ev for ev in request["evidence"] if ev["kind"] == "knowledge_version")
    wrong["checks"][0]["evidence"] = [old_input]
    with pytest.raises(DomainError) as exc:
        kernel.command("review.submit", wrong, current["version"], actor=actor)
    assert exc.value.code == "EVIDENCE_MISMATCH"
    assert kernel.row("reviews", current["id"])["data"]["status"] == "pending"
    assert kernel.atomic(verification.autocheck) == 1
    assert kernel.row("missions", w.mission)["data"]["accepted_keys"] == ["calculation"]


@pytest.mark.parametrize("child_outcome", ["cancel", "pass", "fail", "timeout", "revoke", "stale"])
def test_t11_single_slot_delegation_does_not_repeat_parent_or_lose_prior_pass(kernel, child_outcome):
    w = world(kernel)
    kernel.command(
        "mission.revise",
        *revision(kernel, w.mission, [{"key": "calculation", "text": "artifact.nonempty"}]),
    )
    kernel.settings.global_slots = 1
    args = {"criteria": ["artifact.nonempty"], "assigned_agent_id": w.agent}
    if child_outcome == "stale":
        item_id, edition = accepted(kernel, w.project)
    parent = task("P", **args)
    ids = w.graph(
        [task("U", **args), parent, task("B", **args)], [("U", "P"), ("P", "B")], {"calculation": ["P"]}
    )
    deliver(kernel, w, b"prior", "text/plain")
    assert kernel.atomic(verification.autocheck) == 1
    assert len(w.schedule()) == 1
    lease, actor = w.claim()
    assert lease["task_id"] == ids["P"]
    charge = kernel.atomic(lambda tx: budget.begin(tx, lease["run_id"], "parent"))
    kernel.atomic(lambda tx: budget.settle(tx, charge, 1))
    amount = [{"unit": "calls", "amount": 1}]
    assignment = kernel.command(
        "agent.create",
        {
            "project_id": w.project,
            "spec": w.spec | {"name": "child"},
            "allocations": amount,
        },
        actor=actor,
    )["resource"]["id"]
    body = {
        "parent_task_id": ids["P"],
        "base_revision": lease["graph_revision"],
        "criteria_version": lease["criteria_version"],
        "assignment": assignment,
        "allocations": amount,
        "reason": "Bounded independent child",
        "child_spec": task(
            "C",
            criteria=["artifact.nonempty"],
            assigned_agent_id=assignment,
            required_inputs=[edition] if child_outcome == "stale" else [],
            max_attempts=1,
        ),
        "resume_spec": parent | {"client_ref": "resume", "supersedes_id": ids["P"]},
    }
    version = kernel.row("tasks", ids["P"])["version"]
    with pytest.raises(DomainError):
        kernel.command("task.delegate", body | {"assignment": w.agent}, version, actor=actor)
    assert kernel.row("runs", lease["run_id"])["data"]["state"] == "running"
    receipt = kernel.command("task.delegate", body, version, actor=actor)
    with pytest.raises(DomainError):
        kernel.command("task.delegate", body, version, actor=actor)
    assert kernel.row("runs", lease["run_id"])["data"]["state"] == "yielded"
    assigned = receipt["id_map"]
    current = kernel.row("graphs", w.project)["data"]
    assert set(current["nodes"]) == {ids["U"], ids["B"], assigned["C"], assigned["resume"]}
    assert current["mappings"] == [
        {"criterion_key": "calculation", "targets": [{"task_id": assigned["resume"]}]}
    ]
    assert len(kernel.rows("_equivalence")) == 1
    assert kernel.row("tasks", ids["U"])["data"]["state"] == "succeeded"
    assert kernel.row("tasks", ids["P"])["data"]["state"] == "cancelled"
    [delegate] = kernel.rows("delegations")
    assert delegate["data"]["state"] == "waiting"
    if child_outcome == "cancel":
        kernel.command(
            "task.control",
            {
                "task_id": assigned["C"],
                "action": "cancel",
                "reason": "child withdrawn",
            },
            kernel.row("tasks", assigned["C"])["version"],
        )
        assert w.schedule() == []
        assert kernel.row("tasks", assigned["resume"])["data"]["state"] == "blocked"
        return
    if child_outcome in ("fail", "timeout"):
        assert len(w.schedule()) == 1
        child, runner = w.claim()
        assert child["task_id"] == assigned["C"]
        if child_outcome == "fail":
            failed = {
                "run_id": child["run_id"],
                "fence": child["fence"],
                "result": {"status": "failed", "error_code": "FAILED", "usage": [], "output_refs": []},
            }
            kernel.atomic(
                lambda tx: execution.finish(tx, tx.get("runs", child["run_id"]), failed), runner
            )
        else:
            now = kernel.settings.clock()
            kernel.settings.clock = lambda: now + timedelta(seconds=kernel.settings.lease_seconds + 1)
            kernel.atomic(execution.sweep)
        assert kernel.row("tasks", assigned["C"])["data"]["state"] == "failed"
        assert not w.schedule()
        assert kernel.row("tasks", assigned["resume"])["data"]["state"] == "blocked"
        assert kernel.row("delegations", delegate["id"])["data"]["state"] == "blocked"
        return
    deliver(kernel, w, b"child result", "text/plain")
    if child_outcome in ("revoke", "stale"):
        if child_outcome == "revoke":
            [grant] = [
                g
                for g in kernel.rows("grants")
                if g["data"]["principal_id"] == assignment and g["data"]["capability_id"] == w.runtime
            ]
            kernel.command(
                "grant.configure",
                {"action": "revoke", "grant_id": grant["id"], "reason": "withdrawn"},
                grant["version"],
            )
            kernel.atomic(verification.autocheck)
        else:
            accepted(kernel, w.project, "v2", item_id)
        assert kernel.row("tasks", assigned["C"])["data"]["stale"]
        assert not w.schedule()
        assert kernel.row("tasks", assigned["resume"])["data"]["state"] == "blocked"
        assert kernel.row("delegations", delegate["id"])["data"]["state"] == "blocked"
        return
    assert kernel.atomic(verification.autocheck) == 1
    for _ in range(2):
        kernel.atomic(lambda tx: goals.refresh(tx, w.project))
    assert kernel.row("delegations", delegate["id"])["data"]["state"] == "released"
    assert len(w.schedule()) == 1
    assert not w.schedule()
    resumed = w.claim()
    assert resumed[0]["task_id"] == assigned["resume"]
    assert resumed[0]["segment_kind"] == "resume"
    assert resumed[0]["execution_round_id"] == lease["execution_round_id"]
    deliver(kernel, w, b"parent result", "text/plain", resumed)
    assert kernel.atomic(verification.autocheck) == 1
    assert kernel.row("tasks", ids["B"])["data"]["state"] == "ready"
    assert kernel.row("tasks", assigned["resume"])["data"]["execution_rounds"] == 1
    assert kernel.row("budgets", w.account)["data"]["settled"] == 4  # U, P, C, P′


def test_t07_old_plan_cannot_finish_after_revision(kernel):
    w = world(kernel)
    current = w.graph([task("old")])["old"]
    assert len(w.schedule()) == 1
    lease, actor = w.claim()
    replaced = task("new", supersedes_id=current)
    receipt = kernel.command(
        "graph.revise", *graph(kernel, w.project, tasks=[replaced], remove_task_ids=[current])
    )
    latest = receipt["id_map"]["new"]
    assert kernel.row("tasks", current)["data"]["state"] == "cancelled"
    assert kernel.row("tasks", latest)["data"]["execution_rounds"] == 1
    with pytest.raises(DomainError):
        kernel.atomic(
            lambda tx: knowledge.upload(
                tx,
                {
                    "run_id": lease["run_id"],
                    "fence": lease["fence"],
                    "data_base64": "eA==",
                    "mime": "text/plain",
                },
                tx.get("runs", lease["run_id"]),
            ),
            actor,
        )
    assert not kernel.rows("artifacts")
    kernel.atomic(execution.sweep)
    assert len(w.schedule()) == 1
    assert w.claim()[0]["task_id"] == latest


def test_t07_replacing_a_task_does_not_reset_attempts_on_same_bytes(kernel):
    w = world(kernel)
    file = propose(kernel, w.project, "v1")["provenance"][0]
    first = w.graph([task("old", max_attempts=1, required_inputs=[file])])["old"]
    w.schedule()
    lease, actor = w.claim()
    kernel.atomic(
        lambda tx: execution.finish(
            tx,
            tx.get("runs", lease["run_id"]),
            {
                "run_id": lease["run_id"],
                "fence": lease["fence"],
                "result": {"status": "failed", "error_code": "FAILED", "usage": [], "output_refs": []},
            },
        ),
        actor,
    )
    same_file = propose(kernel, w.project, "v1")["provenance"][0]
    assert same_file != file
    clone = task(
        "clone",
        supersedes_id=first,
        new_input_confirmed=True,
        required_inputs=[same_file],
        max_attempts=1,
    )
    with pytest.raises(DomainError):
        kernel.command("graph.revise", *graph(kernel, w.project, tasks=[clone], remove_task_ids=[first]))
    clone["new_input_confirmed"] = False
    result = kernel.command(
        "graph.revise", *graph(kernel, w.project, tasks=[clone], remove_task_ids=[first])
    )
    assert kernel.row("tasks", result["id_map"]["clone"])["data"]["execution_rounds"] == 1
    assert not w.schedule()


def test_t06_file_corruption_makes_verified_result_unusable(kernel):
    w = world(kernel)
    _, version = accepted(kernel, w.project)
    ids = reproduction_graph(kernel, w, version)
    review = deliver(kernel, w, {"n": 4, "sum": 20, "mean": 5.0})
    assert kernel.atomic(verification.autocheck) == 1
    assert kernel.row("missions", w.mission)["data"]["accepted_keys"] == ["calculation"]
    source = (CSV / "v1.csv").read_bytes()
    files = kernel.atomic(lambda tx: tx.files)
    paths = [p for p in files.rglob("*") if p.is_file() and p.read_bytes() == source]
    assert len(paths) == 1
    paths[0].write_bytes(b"corruption")
    kernel.atomic(lambda tx: goals.refresh(tx, w.project))
    assert kernel.row("reviews", review["id"])["data"]["status"] == "pass"
    assert kernel.row("missions", w.mission)["data"]["accepted_keys"] == []
    assert kernel.row("tasks", ids["A"])["data"]["stale"]
    assert not w.schedule()


def revision(kernel, mission_id, acceptance):
    current = kernel.row("missions", mission_id)
    return {
        "mission_id": mission_id,
        "objective": current["data"]["objective"],
        "acceptance": acceptance,
        "deadline": current["data"]["deadline"],
        "reason": "Update evidence requirement",
    }, current["version"]


def other_world(kernel, w, name="Second"):
    from tests.support import World, worker

    project = kernel.command("project.create", {"mission_id": w.mission, "name": name})["resource"]["id"]
    spec = w.spec | {"name": name, "context_scope_ids": [project]}
    agent = kernel.command("agent.create", {"project_id": project, "spec": spec, "allocations": []})[
        "resource"
    ]["id"]
    for original in kernel.rows("grants"):
        g = original["data"]
        if g["principal_id"] == w.agent:
            kernel.command(
                "grant.configure",
                {
                    "action": "grant",
                    "grant_id": None,
                    "principal_id": agent,
                    "capability_id": g["capability_id"],
                    "actions": g["actions"],
                    "expires_at": None,
                    "scope": {"kind": "project", "id": project},
                },
            )
    other = World(**(vars(w) | {"agent": agent, "project": project, "spec": spec}))
    other.worker, other.w, other.worker_token = worker(kernel, project, w.runtime)
    return other


@pytest.mark.parametrize("other_decision", ["pass", "release"])
def test_t07_all_projects_must_satisfy_each_assigned_criterion_after_revise(kernel, other_decision):
    w = world(kernel)
    other = other_world(kernel, w)
    old = {}
    for site in (w, other):
        ids = site.graph([task("A")], mappings={"calculation": ["A"]})
        old[site.project] = ids["A"]
    cross = {"from": {"task_id": old[w.project]}, "to": {"task_id": old[other.project]}}
    with pytest.raises(DomainError):
        kernel.command(
            "graph.revise",
            *graph(kernel, w.project, edges=[cross], mappings={"calculation": [cross["from"]]}),
        )
    with pytest.raises(DomainError):
        kernel.command("graph.revise", *graph(kernel, w.project, mappings={"calculation": [cross["to"]]}))

    kernel.command(
        "mission.revise",
        *revision(kernel, w.mission, [{"key": "calculation", "text": "artifact.nonempty"}]),
    )

    def progress():
        return kernel.row("missions", w.mission)["data"]

    assert len(progress()["obligations"]) == 2
    assert all(o["status"] == "pending" for o in progress()["obligations"])
    for site in (w, other):
        drop = site is other and other_decision == "release"
        predecessor = old[site.project]
        replacement = task("current", supersedes_id=predecessor)
        payload, expected = graph(
            kernel,
            site.project,
            tasks=[] if drop else [replacement],
            mappings={"calculation": [] if drop else [{"client_ref": "current"}]},
            remove_task_ids=[predecessor],
        )
        assert kernel.command("graph.revise", payload, expected, preview=True)["valid"]
        kernel.command("graph.revise", payload, expected)
        if not drop:
            review = deliver(kernel, site, b"supported", "text/plain")
            assert not progress()["complete"]
            assert kernel.atomic(verification.autocheck) == 1
            assert kernel.row("reviews", review["id"])["data"]["status"] == "pass"
        if site is w:
            assert progress()["unmapped_keys"] == ["calculation"]
            assert not progress()["accepted_keys"]
            assert not progress()["complete"]
    assert progress()["accepted_keys"] == ["calculation"]
    assert progress()["complete"]
    assert {o["status"] for o in progress()["obligations"]} == (
        {"mapped", "released"} if other_decision == "release" else {"mapped"}
    )


def test_t15_owner_previews_then_revises_only_the_report_criterion(kernel):
    w = world(kernel, limit=10)
    _, source = accepted(kernel, w.project)
    ids = reproduction_graph(kernel, w, source)
    answers = json.loads((CSV / "oracle.json").read_text())["v1"]
    first = deliver(kernel, w, answers["A"])
    assert kernel.atomic(verification.autocheck) == 1
    second = deliver(kernel, w, answers["B"].encode(), "text/plain")
    assert kernel.atomic(verification.autocheck) == 1
    before = kernel.row("missions", w.mission)
    assert before["data"]["complete"] and len(before["data"]["accepted_keys"]) == 2
    acceptance = before["data"]["acceptance"]
    change = [acceptance[0], acceptance[1] | {"text": "正文均值对应 A 的版本"}]
    patch, expected = revision(kernel, w.mission, change)
    events = kernel.events()
    plan = kernel.command("mission.revise", patch, expected, preview=True)
    impacted = {r["id"] for r in plan["affected"]}
    snapshots = {r["data"]["request"]["snapshot_id"] for r in (first, second)}
    assert plan["valid"] and impacted >= snapshots | set(ids.values()) | {w.mission}
    assert kernel.row("missions", w.mission) == before
    assert kernel.events() == events
    kernel.command("mission.revise", patch, expected)
    after = kernel.row("missions", w.mission)["data"]
    assert after["criteria_version"] == before["data"]["criteria_version"] + 1
    assert after["acceptance"] == change
    assert not after["complete"] and not after["accepted_keys"]
    assert set(after["unmapped_keys"]) == {"calculation", "traceability"}
    assert all(kernel.row("tasks", tid)["data"]["stale"] for tid in ids.values())
    assert all(kernel.row("snapshots", sid)["data"]["stale"] for sid in snapshots)
    assert all(kernel.row("reviews", r["id"])["data"]["status"] == "pass" for r in (first, second))
    assert not w.schedule()
    old_submission = review_for(second)
    denied = {"id": verification.VERIFIER, "role": "V"}
    with pytest.raises(DomainError):
        kernel.command("review.submit", old_submission, second["version"], actor=denied)
    assert kernel.row("budgets", w.account)["data"]["settled"] == 2
    artifact = kernel.row("runs", old_submission["target_run_id"])["data"]["result_refs"][0]
    assert (
        kernel.atomic(lambda tx: knowledge.content(tx, **artifact), kernel.owner) == answers["B"].encode()
    )


def test_t12_pending_artifact_removed_supersedes_review_and_never_succeeds(kernel):
    w = world(kernel)
    tid = w.graph([task("evidence")])["evidence"]
    review = deliver(kernel, w, b"local evidence", "text/plain")
    ev = review["data"]["request"]["evidence"][0]
    files = kernel.atomic(lambda tx: tx.files)
    (files / ev["sha256"]).unlink()
    assert kernel.atomic(verification.autocheck) == 1
    assert kernel.row("reviews", review["id"])["data"]["status"] == "superseded"
    assert kernel.row("tasks", tid)["data"]["stale"]
    assert not w.schedule()


def test_t12_review_targets_must_match_and_only_one_competing_verdict_commits(kernel):
    w = world(kernel)
    _, source = accepted(kernel, w.project)
    ids = reproduction_graph(kernel, w, source)
    [queued] = w.schedule()
    lease, actor = w.claim()
    derived = kernel.command(
        "agent.create",
        {
            "spec": w.spec | {"name": "author child"},
            "project_id": w.project,
            "allocations": [{"unit": "calls", "amount": 1}],
        },
        actor=actor,
    )["resource"]["id"]
    review = deliver(kernel, w, {"n": 4, "sum": 20, "mean": 5.0}, claimed=(lease, actor))
    body = review_for(review)
    expected = review["version"]
    assert queued["id"] == body["target_run_id"]
    for ident in (w.agent, derived):
        assert not kernel.atomic(
            lambda tx, ident=ident: verification.independent(tx, tx.get("runs", queued["id"]), ident)
        )
        with pytest.raises(DomainError) as exc:
            kernel.command("review.submit", body, expected, actor={"id": ident, "role": "V"})
        assert exc.value.status == 403
    reviewer = {"id": verification.VERIFIER, "role": "V"}
    checks = body["checks"]
    output = [
        ev
        for ev in body["evidence"]
        if ev["kind"] == "artifact" and kernel.row("artifacts", ev["id"])["data"]["run_id"]
    ]
    assert len(output) == 1
    invalid = [
        {"task_id": ids["B"]},
        {"target_run_id": uid()},
        {"snapshot_id": uid()},
        {"manifest_hash": "f" * 64},
        {"criteria_version": body["criteria_version"] + 1},
        {"checks": checks[:1]},
        {"checks": [*checks, checks[0]]},
        {"checks": [*checks, checks[0] | {"key": "unrelated"}]},
        {"checks": [c | {"evidence": output} for c in checks], "evidence": output},
        {"verdict": "fail", "reason": "claiming a known-good result is wrong"},
    ]
    for patch in invalid:
        with pytest.raises(DomainError) as exc:
            kernel.command("review.submit", body | patch, expected, actor=reviewer)
        assert exc.value.status == 422
    assert kernel.row("tasks", ids["A"])["data"]["state"] == "verifying"
    assert not kernel.row("missions", w.mission)["data"]["accepted_keys"]
    barrier = Barrier(2)

    def submit(_):
        barrier.wait(timeout=10)
        try:
            kernel.command("review.submit", body, expected, actor=reviewer)
            return 200
        except DomainError as error:
            return error.status

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(submit, range(2))) == [200, 409]
    assert len(kernel.rows("_proofs")) == 1
    assert kernel.row("missions", w.mission)["data"]["accepted_keys"] == ["calculation"]


@pytest.mark.parametrize("cause", ["pause", "expiry", "graph"])
def test_t12_ticket_read_only_and_bound_to_pending_round(kernel, cause):
    w = world(kernel)
    tid = w.graph([task("probe")])["probe"]
    review = deliver(kernel, w, b"one eligible artifact", "text/plain")
    ev = review["data"]["request"]["evidence"][0]
    token = kernel.atomic(lambda tx: verification.evidence_ticket(tx, review["id"]))
    ticket = kernel.authenticate(token)

    def fetch():
        return kernel.atomic(
            lambda tx: knowledge.content(tx, ev["kind"], ev["id"], ev["version"]), ticket
        )

    assert fetch() == b"one eligible artifact"
    with pytest.raises(DomainError):
        kernel.command("review.submit", review_for(review), review["version"], actor=ticket)
    if cause == "pause":
        kernel.command("system.pause", {"paused": True, "reason": "suspend"})
        with pytest.raises(DomainError):
            fetch()
        kernel.command(
            "system.pause", {"paused": False, "reason": "resume"}, kernel.row("system", SYSTEM)["version"]
        )
    elif cause == "expiry":
        now = kernel.settings.clock()
        kernel.settings.clock = lambda: now + timedelta(seconds=kernel.settings.approval_seconds + 1)
    else:
        kernel.command("graph.revise", *graph(kernel, w.project, tasks=[task("other")]))
    with pytest.raises(DomainError):
        fetch()
    verifier = {"id": verification.VERIFIER, "role": "V"}
    with pytest.raises(DomainError):
        kernel.command("review.submit", review_for(review), review["version"], actor=verifier)
    kernel.atomic(verification.autocheck)
    assert kernel.row("reviews", review["id"])["data"]["status"] == "superseded"
    if cause == "graph":
        assert not any(r["data"]["status"] == "pass" for r in kernel.rows("reviews"))
        assert kernel.row("tasks", tid)["data"]["state"] == "blocked"
    else:
        [replacement] = [r for r in kernel.rows("reviews") if r["id"] != review["id"]]
        assert (
            replacement["data"]["request"]["target_run_id"] == review["data"]["request"]["target_run_id"]
        )
        assert replacement["data"]["status"] == "pass"
        assert kernel.row("tasks", tid)["data"]["state"] == "succeeded"
    assert len(kernel.rows("runs")) == 1


def test_t12_abstain_handoff_then_decline_preserves_both_decisions(kernel):
    w = world(kernel)
    tid = w.graph([task("report", criteria=["Does this argument establish its claim?"])])["report"]
    first = deliver(kernel, w, b"ambiguous", "text/plain")
    assert kernel.atomic(verification.autocheck) == 1
    assert kernel.row("reviews", first["id"])["data"]["status"] == "abstain"
    [manual] = [r for r in kernel.rows("reviews") if r["id"] != first["id"]]
    assert manual["data"]["reviewer_kind"] == "human"
    assert manual["data"]["request"]["manifest_hash"] == first["data"]["request"]["manifest_hash"]
    assert kernel.atomic(verification.autocheck) == 0
    kernel.command(
        "review.submit",
        review_for(manual)
        | {"verdict": "abstain", "checks": [], "evidence": [], "reason": "Insufficient corroboration"},
        manual["version"],
    )
    assert kernel.row("tasks", tid)["data"]["state"] == "blocked"
    assert not w.schedule()
    assert len(kernel.rows("reviews")) == 2
    assert len(kernel.rows("runs")) == 1


def test_t12_two_rejections_exhaust_work_and_no_manual_retry(kernel):
    w = world(kernel)
    _, source = accepted(kernel, w.project)
    ids = reproduction_graph(kernel, w, source)
    for _ in range(2):
        review = deliver(kernel, w, {"n": 4, "sum": 20, "mean": 6.0})
        assert kernel.atomic(verification.autocheck) == 1
        final = kernel.row("reviews", review["id"])["data"]
        assert final["status"] == "fail" and final["checks"]
    current = kernel.row("tasks", ids["A"])
    assert current["data"]["state"] == "failed"
    with pytest.raises(DomainError):
        kernel.command(
            "task.control",
            {"task_id": ids["A"], "action": "retry", "reason": "exhausted"},
            current["version"],
        )
    assert not w.schedule()
    assert kernel.row("budgets", w.account)["data"]["settled"] == 2
    assert not kernel.row("missions", w.mission)["data"]["accepted_keys"]


def test_t11_two_active_parents_cannot_delegate_into_a_deadlock(kernel):
    w = world(kernel)
    kernel.settings.global_slots = kernel.settings.project_slots = 2
    parents = {name: task(name, assigned_agent_id=w.agent) for name in ("one", "two")}
    ids = w.graph(list(parents.values()))
    assert len(w.schedule()) == 2
    claims = [w.claim(), w.claim()]
    amount = [{"unit": "calls", "amount": 1}]
    submissions = []
    for lease, actor in claims:
        name = next(k for k, v in ids.items() if v == lease["task_id"])
        child = kernel.command(
            "agent.create",
            {
                "project_id": w.project,
                "spec": w.spec | {"name": "child " + name},
                "allocations": amount,
            },
            actor=actor,
        )["resource"]["id"]
        body = {
            "parent_task_id": ids[name],
            "base_revision": lease["graph_revision"],
            "criteria_version": lease["criteria_version"],
            "assignment": child,
            "allocations": amount,
            "reason": "must reject while peer runs",
            "child_spec": task("child", assigned_agent_id=child),
            "resume_spec": parents[name] | {"client_ref": "resume", "supersedes_id": ids[name]},
        }
        submissions.append((body, kernel.row("tasks", ids[name])["version"], actor))

    start = Barrier(2)

    def request(args):
        body, version, actor = args
        start.wait(timeout=10)
        with pytest.raises(DomainError) as exc:
            kernel.command("task.delegate", body, version, actor=actor)
        return exc.value.status

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(request, submissions)) == [409, 409]
    assert not kernel.rows("delegations") and not kernel.rows("_points")
    assert kernel.row("graphs", w.project)["data"]["revision"] == 1
    assert all(r["data"]["state"] == "running" for r in kernel.rows("runs"))
    for idx, claim in enumerate(claims):
        deliver(kernel, w, {"original": idx}, claimed=claim)
    assert kernel.atomic(verification.autocheck) == 2
    assert all(t["data"]["state"] == "succeeded" for t in kernel.rows("tasks"))


@pytest.mark.parametrize("cancel", [True, False])
def test_t13_manual_block_cannot_bypass_approval_and_cancel_retires_both_states(kernel, cancel):
    from tests.test_runtime_effects import approve, prepare
    from tests.test_runtime_effects import propose as propose_action

    w, _, action = prepare(kernel)
    approval = propose_action(kernel, w, action)
    [original] = kernel.rows("tasks")
    tid = original["id"]

    def control(action):
        kernel.command(
            "task.control",
            {"task_id": tid, "action": action, "reason": "manual"},
            kernel.row("tasks", tid)["version"],
        )

    control("block")
    with pytest.raises(DomainError):
        control("retry")
    approve(kernel, approval)
    assert kernel.row("tasks", tid)["data"]["blocked_reason"] == "MANUAL_BLOCK"
    assert not w.schedule()
    if cancel:
        control("cancel")
        assert kernel.row("approvals", approval["id"])["data"]["status"] == "revoked"
        assert (
            kernel.row("effects", approval["data"]["intent_id"])["data"]["status"]["state"] == "revoked"
        )
        assert not w.schedule()
    else:
        control("retry")
        [run] = w.schedule()
        assert run["data"]["segment_kind"] == "dispatch"
        assert run["data"]["recovery_point_id"] == original["meta"]["recovery_point_id"]


@pytest.mark.parametrize("task_grant", [True, False])
def test_t07_planning_leaf_requires_explicit_scope_and_keeps_parent_mapping(kernel, task_grant):
    w = world(kernel)
    ids = w.graph(
        [task("assigned", priority=1), task("planner", priority=99)],
        mappings={"calculation": ["assigned"]},
    )
    kernel.settings.global_slots = 1
    tid = ids["planner"]
    if task_grant:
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
    assert len(w.schedule()) == 1
    lease, actor = w.claim()
    assert lease["task_id"] == tid
    patch, expected = graph(
        kernel,
        w.project,
        remove_task_ids=[tid],
        tasks=[task("planned")],
        mappings={"calculation": [{"task_id": ids["assigned"]}]},
    )
    with pytest.raises(DomainError) as exc:
        kernel.command(
            "graph.revise",
            patch | {"mappings": [{"criterion_key": "calculation", "targets": []}]},
            expected,
            actor=actor,
        )
    assert exc.value.status == 403
    assert kernel.row("graphs", w.project)["data"]["revision"] == 1
    if not task_grant:
        with pytest.raises(DomainError) as exc:
            kernel.command("graph.revise", patch, expected, actor=actor)
        assert exc.value.status == 403
        return
    result = kernel.command("graph.revise", patch, expected, actor=actor)
    assert kernel.row("runs", lease["run_id"])["data"]["state"] == "cancelled"
    assert kernel.row("tasks", tid)["data"]["state"] == "cancelled"
    assert set(kernel.row("graphs", w.project)["data"]["nodes"]) == {
        ids["assigned"],
        result["id_map"]["planned"],
    }
    assert kernel.row("missions", w.mission)["data"]["obligations"][0]["status"] == "mapped"
