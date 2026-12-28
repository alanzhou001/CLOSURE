"""T27–T30. A single private conversation can have many independently reviewed commissions."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Barrier

import pytest

from closure import goals, runner
from closure.core import DomainError, uid
from tests.test_m4_apply import loopback, snapshot
from tests.test_m4_dialogue import start, version
from tests.test_m4_identity import identity
from tests.test_m4_intakes import create, draft, file, managed, read, submit, submit_body
from tests.test_m4_planning import binding


def source(k, thread):
    return dict(**thread, prepared_at=None, source_turn_id=None, thread_version=version(k, thread))


def prepare(k):
    actor = managed(k)
    person = identity(k, "CEO", True)
    return actor, start(k, actor, person)


def review(k, a, thread, doc):
    doc.update(receiver="coordinator", identity_id=thread["identity_id"])
    i = create(k, a, doc, source(k, thread))
    submit(k, a, i)
    return read(k, a, i)


def command(q):
    packet = q["review"]
    p = binding(q)
    if "target" in packet["draft"]:
        p["target_id"] = packet["draft"]["target"]["project_id"]
    if "budget_changes" in packet:
        p["budget_changes"] = packet["budget_changes"]
    return p


def approve(k, a, q, body=None, **options):
    return k.command("proposal.approve_apply", body or command(q), q["review"]["version"], a, **options)


def apply(k, a, q):
    return k.row("applications", approve(k, a, q)["resource"]["id"])["data"]


def target(k, pid, actor=None, **patch):
    project = k.row("projects", pid)
    mission = k.row("missions", project["data"]["mission_id"])
    return (
        dict(
            project_id=pid,
            project_version=project["version"],
            mission_id=mission["id"],
            graph_revision=project["data"]["graph_revision"],
            criteria_version=mission["data"]["criteria_version"],
            executor_id=actor,
            after_task_ids=[],
            mappings=[],
        )
        | patch
    )


def append(k, receipt, **kwargs):
    doc = draft(
        space_id=receipt["space_id"],
        space_name="",
        project_name=k.row("projects", receipt["project_id"])["data"]["name"],
        limit=2,
        target=target(k, receipt["project_id"], receipt.get("identity_id"), **kwargs),
    )
    for t in doc["tasks"]:
        t["assignee_id"] = doc["target"]["executor_id"]
    return doc


def seeded(k):
    a, thread = prepare(k)
    q = review(k, a, thread, draft(limit=2))
    receipt = apply(k, a, q)
    return a, thread, receipt


def work(k):
    runner.tick(k, True)
    runner.tick(k, True)


def test_t30_append_before_execution_keeps_ready_queue_and_prior_allowance(kernel, tmp_path, monkeypatch):
    k = kernel
    monkeypatch.setenv("CLOSURE_HOME", str(tmp_path / "home"))
    a, thread, first = seeded(k)
    original = k.rows("tasks")
    assert sorted(t["data"]["state"] for t in original) == ["pending", "ready"]
    draft2 = append(k, first, after_task_ids=first["task_ids"][-1:])
    q = review(k, a, thread, draft2)
    assert [r["new_limit"] for r in q["review"]["budget_changes"]] == [4, 4]
    with pytest.raises(DomainError, check=lambda e: e.code == "APPROVAL_STALE"):
        approve(k, a, q, {**command(q), "budget_changes": []})
    assert k.rows("tasks") == original
    apply(k, a, q)
    assert [k.row("tasks", r["id"]) for r in original] == original
    with loopback(k):
        work(k)
        work(k)
    assert len(k.rows("runs")) == 4 and all(t["data"]["state"] == "succeeded" for t in k.rows("tasks"))
    assert all(a["data"]["settled"] == 4 for a in k.rows("budgets"))


def test_t30_chat_append_preserves_proofs_and_executes_once(
    kernel, tmp_path, monkeypatch, record_property
):
    k = kernel
    monkeypatch.setenv("CLOSURE_HOME", str(tmp_path / "home"))
    a, thread, original = seeded(k)
    pid = original["project_id"]
    with loopback(k):
        work(k)
        old = k.row("graphs", pid)["data"]
        old_reviews = k.rows("reviews")
        assert len(old_reviews) == 2 and k.rows("missions")[0]["data"]["complete"]
        doc = append(k, original, after_task_ids=[original["task_ids"][1]])
        doc["material"] = file("x\n10\n12\n")
        q = review(k, a, thread, doc)
        assert q["data"]["target_id"] == pid and q["review"]["data"]["graph_revision"] == 1
        assert q["review"]["draft"] == doc
        assert [(c["scope"], c["old_limit"], c["new_limit"]) for c in q["review"]["budget_changes"]] == [
            ("global", 2, 4),
            ("project", 2, 4),
        ]
        before = snapshot(k)
        budgets = k.rows("budgets")
        assert approve(k, a, q, preview=True)["valid"]
        for wrong in [binding(q), dict(command(q), target_id=uid()), dict(command(q), budget_changes=[])]:
            with pytest.raises(DomainError, check=lambda exc: exc.code == "APPROVAL_STALE"):
                approve(k, a, q, wrong)
        assert snapshot(k) == before and k.rows("budgets") == budgets
        key = uid()
        result = approve(k, a, q, key=key)
        receipt = k.row("applications", result["resource"]["id"])["data"]
        assert approve(k, a, q, key=key) == result
        assert receipt["operation"] == "append" and receipt["graph_revision"] == 2
        assert original["operation"] == "create" and original["graph_revision"] == 1
        assert not set(original["task_ids"]) & set(receipt["task_ids"])
        for f in (
            "project_id",
            "space_id",
            "mission_id",
            "agent_id",
            "identity_id",
            "worker_id",
            "budget_id",
        ):
            assert original[f] == receipt[f]
        graph = k.row("graphs", pid)["data"]
        assert graph["mappings"] == old["mappings"]
        assert len(graph["nodes"]) == 4 and len(graph["edges"]) == 3
        assert (
            dict(from_task_id=original["task_ids"][1], to_task_id=receipt["task_ids"][0])
            in graph["edges"]
        )
        assert all(e in graph["edges"] for e in old["edges"])
        assert len(k.rows("_equivalence")) == 2
        assert k.rows("reviews") == old_reviews
        assert all(
            k.atomic(lambda tx: goals.current_proof(tx, tx.get("tasks", tid))) for tid in old["nodes"]
        )
        assert k.rows("missions")[0]["data"]["complete"]
        assert len(k.rows("projects")) == len(k.rows("missions")) == len(k.rows("workers")) == 1
        work(k)
        assert len(k.rows("runs")) == 4
        from closure import knowledge

        outputs = [
            knowledge.read_file(k.settings.files, r["data"]["sha256"])
            for r in k.rows("artifacts")
            if r["data"]["run_id"]
        ]
        assert outputs[-1] == b"n=2, sum=22, mean=11.0\n" and outputs[1] == b"n=3, sum=12, mean=4.0\n"
        assert all(t["data"]["state"] == "succeeded" for t in k.rows("tasks"))
        assert all(x["data"]["settled"] == 4 for x in k.rows("budgets"))
        assert all(len(k.rows(kind)) == 2 for kind in ("intakes", "proposals", "applications"))
        assert not k.rows("effects") and not k.rows("turns")
        assert len(k.rows("conversations")) == 1
        assert approve(k, a, q, key=key) == result
        record_property(
            "conversation_append",
            dict(
                original=original,
                receipt=receipt,
                prior=old,
                graph=graph,
                proofs=len(k.rows("_equivalence")),
                changes=command(q)["budget_changes"],
            ),
        )


def test_t30_append_to_handmade_empty_project_keeps_mission_identity(kernel, tmp_path, monkeypatch):
    k = kernel
    monkeypatch.setenv("CLOSURE_HOME", str(tmp_path / "home"))
    a, thread = prepare(k)
    space = k.command("space.create", dict(name="工作区"), actor=a)["resource"]["id"]
    result = k.command(
        "mission.create",
        dict(
            space_id=space,
            objective="原始目标",
            deadline=None,
            first_project={"name": "原项目"},
            acceptance=draft()["criteria"],
        ),
        actor=a,
    )
    pid = result["id_map"]["first_project"]
    doc = append(
        k,
        dict(space_id=space, project_id=pid),
        mappings=[dict(task_key="A", criterion_key="C1"), dict(task_key="B", criterion_key="C2")],
    )
    q = review(k, a, thread, doc)
    assert q["review"]["data"]["graph_revision"] == 0
    with pytest.raises(DomainError, check=lambda exc: exc.code == "APPROVAL_STALE"):
        approve(k, a, q, binding(q))
    approved = apply(k, a, q)
    assert approved["operation"] == "append" and approved["project_id"] == pid
    assert len(k.rows("missions")) == len(k.rows("projects")) == 1
    assert k.rows("missions")[0]["data"]["objective"] == "原始目标"
    assert k.row("workers", approved["worker_id"])["meta"]["task_ids"] == approved["task_ids"]
    assert k.row("agents", approved["agent_id"])["meta"]["assigned_only"]
    with loopback(k):
        work(k)
    assert k.rows("missions")[0]["data"]["complete"]
    assert len(k.rows("runs")) == 2


@pytest.mark.parametrize(
    "stage", ["before_commission_graph", "after_commission_graph", "commission_receipt", "before_commit"]
)
def test_t30_append_rolls_back_every_logical_write(kernel, stage, monkeypatch):
    k = kernel
    a, thread, first = seeded(k)
    extra = append(k, first)
    extra["material"] = file("x\n55\n72\n")
    q = review(k, a, thread, extra)
    before = snapshot(k)
    compare = [
        "graphs",
        "tasks",
        "workers",
        "missions",
        "applications",
        "intakes",
        "budgets",
        "projects",
        "proposals",
    ]
    records = {kind: k.rows(kind) for kind in compare}

    def crash(*args):
        raise RuntimeError("isolated approval fault")

    with monkeypatch.context() as patch:
        patch.setitem(k.settings.hooks, stage, crash)
        with pytest.raises(RuntimeError, match="isolated approval fault"):
            approve(k, a, q)
    assert {kind: k.rows(kind) for kind in compare} == records
    assert snapshot(k) == before
    receipt = apply(k, a, q)
    assert receipt["graph_revision"] == 2
    assert len(k.rows("applications")) == 2 and len(k.rows("tasks")) == 4


@pytest.mark.parametrize("conflict", ["replay", "double", "another_plan"])
def test_t30_append_compare_and_swap_across_windows(kernel, conflict):
    k = kernel
    a, thread, first = seeded(k)
    q = review(k, a, thread, append(k, first))
    other = review(k, a, thread, append(k, first)) if conflict == "another_plan" else q
    before = Barrier(2)
    key = uid()

    def commit(i):
        before.wait(8)
        try:
            return approve(k, a, [q, other][i], key=key if not i or conflict == "replay" else uid())
        except DomainError as e:
            return e.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(commit, [0, 1]))
    if conflict == "replay":
        assert isinstance(replies[0], dict) and replies[0] == replies[1]
    else:
        assert sum(isinstance(r, dict) for r in replies) == 1
        assert ("APPROVAL_STALE" if conflict == "another_plan" else "STALE_VERSION") in replies
    assert len(k.rows("missions")) == len(k.rows("projects")) == 1
    assert len(k.rows("applications")) == 2 and len(k.rows("tasks")) == 4
    assert k.rows("graphs")[0]["data"]["revision"] == 2


@pytest.mark.parametrize(
    "change",
    [
        "other_thread",
        "other_agent",
        "changed_target",
        "foreign_task",
        "capacity",
        "orphan",
        "cross_space",
        "foreign_execution",
        "spoof_link",
        "foreign_mission",
        "graph",
        "grant",
        "budget",
        "not_coordinator",
        "inactive",
        "target_missing",
    ],
)
def test_t30_private_append_fails_closed(kernel, change):
    k = kernel
    a, thread, first = seeded(k)
    doc = append(k, first)
    doc.update(receiver="coordinator", identity_id=thread["identity_id"])
    src = source(k, thread)
    if change == "other_thread":
        src["conversation_id"] = uid()
    if change == "other_agent":
        doc["identity_id"] = first["identity_id"]
    if change == "foreign_task":
        doc["target"]["after_task_ids"] = [uid()]
    if change == "cross_space":
        doc["space_id"] = k.command("space.create", dict(name="same"), actor=a)["resource"]["id"]
    if change == "foreign_execution":
        doc["target"]["executor_id"] = thread["identity_id"]
        for t in doc["tasks"]:
            t["assignee_id"] = thread["identity_id"]
    if change == "foreign_mission":
        doc["target"]["mission_id"] = uid()
    if change == "target_missing":
        src = None
    if change in (
        "other_thread",
        "other_agent",
        "foreign_task",
        "cross_space",
        "foreign_mission",
        "target_missing",
    ):
        prev = snapshot(k)
        with pytest.raises(DomainError) as err:
            create(k, a, doc, src)
        assert err.value.code in ("SCOPE_DENIED", "NOT_FOUND")
        assert snapshot(k) == prev and len(k.rows("intakes")) == 1
        return
    if change == "spoof_link":
        doc["target"]["mappings"] = [dict(task_key="A", criterion_key="C2")]
    if change == "orphan":
        doc["target"]["mappings"] = [dict(task_key="NOT_HERE", criterion_key="C1")]
    i = create(k, a, doc, src)
    if change in ("foreign_execution", "spoof_link", "orphan"):
        with pytest.raises(DomainError) as err:
            submit(k, a, i)
        assert err.value.code in ("SCOPE_DENIED", "INVALID_INPUT")
        assert len(k.rows("proposals")) == 1
        return
    submit(k, a, i)
    q = read(k, a, i)
    if change == "changed_target":
        altered = deepcopy(doc)
        del altered["target"]
        with pytest.raises(DomainError) as err:
            k.command("proposal.submit", submit_body(q, altered), q["version"], a)
        assert err.value.code == "SCOPE_DENIED"
        return
    if change == "capacity":
        from closure import decision
        from closure.kernel import issue_worker

        k.atomic(lambda tx: issue_worker(tx, tx.get("workers", first["worker_id"]), gateway=False))
        k.atomic(decision.schedule)
        assert k.rows("runs") and k.rows("runs")[0]["data"]["state"] == "queued"
    if change == "graph":
        from closure import presets

        project = k.row("projects", first["project_id"])
        graph = k.row("graphs", project["id"])["data"]
        body = presets.revise(
            project,
            graph["criteria_version"],
            [],
            mappings={m["criterion_key"]: m["targets"] for m in graph["mappings"]},
        )
        k.command("graph.revise", body, project["version"], a)
    if change == "grant":
        row = k.row("participations", first["agent_id"])
        k.command("participation.revoke", dict(participation_id=row["id"]), row["version"], a)
    if change == "budget":
        account = k.row("budgets", first["budget_id"])
        p = {key: account["data"][key] for key in ("unit", "scope", "mode", "parent_id")}
        k.command(
            "budget.configure", dict(**p, account_id=account["id"], limit_amount=8), account["version"], a
        )
    if change == "not_coordinator":
        chief = k.row("identities", thread["identity_id"])
        k.command(
            "identity.revise",
            dict(identity_id=chief["id"], name="新任", role="负责", coordinator=False),
            chief["version"],
            a,
        )
    if change == "inactive":
        p = k.row("projects", first["project_id"])
        k.command(
            "entity.state",
            dict(resource=dict(kind="project", id=p["id"]), state="paused"),
            p["version"],
            a,
        )
    prev = snapshot(k)
    with pytest.raises(DomainError) as err:
        approve(k, a, q)
    assert err.value.code in ("SCOPE_DENIED", "APPROVAL_STALE", "CAPACITY_BUSY", "SNAPSHOT_STALE")
    assert snapshot(k) == prev
    assert len(k.rows("applications")) == 1 and len(k.rows("tasks")) == 2


def test_t29_private_repeated_clarification_replays_only_selected_brief(kernel, tmp_path):
    import json
    from tests.test_m4_planning import setup, estimate, request, perform, ANSWER

    k = kernel
    questions = iter(["哪一列？", "保留几位小数？", None])

    def clarify(proposal):
        q = next(questions)
        return {"kind": "question", "question": q} if q else proposal

    a, c, calls, existing = setup(k, tmp_path, override=clarify)
    doc = read(k, a, existing)["draft"]
    thread = start(k, a, doc["identity_id"])
    i = create(k, a, doc, source(k, thread))
    assert perform(k, request(k, a, i, c))["state"] == "completed"
    for question, reply in [("哪一列？", "只用 x 列。"), ("保留几位小数？", ANSWER)]:
        q = read(k, a, i)
        assert not q["draft"]["clarification"] and q["question"] == question
        assert not q["review"] and not k.rows("projects")
        with pytest.raises(DomainError, check=lambda e: e.code == "INVALID_INPUT"):
            request(k, a, i, c)
        edited = q["draft"] | dict(clarification=reply)
        k.command("intake.save", dict(intake_id=i, draft=edited), q["version"], a)
        quote = estimate(k, a, i, c)
        payload = json.loads(quote["messages"][1]["content"])
        assert payload["question"] == question and payload["clarification"] == reply
        if reply == ANSWER:
            assert payload["prior_clarifications"] == [dict(question="哪一列？", answer="只用 x 列。")]
        assert thread["conversation_id"] not in str(payload) and "PRIVATE_" not in str(payload)
        assert perform(k, request(k, a, i, c, q=quote))["state"] == "completed"
    q = read(k, a, i)
    assert q["review"]["data"]["state"] == "pending" and q["question"] == "保留几位小数？"
    assert q["clarifications"] == [dict(question="哪一列？", answer="只用 x 列。")]
    assert len(calls) == 4 and not k.rows("projects")


def test_t30_inline_binds_exact_owner_thread_and_turn_but_ignores_later_discussion(kernel, tmp_path):
    from tests.test_m4_dialogue import prepare as dialogue, send, perform

    k = kernel
    a, _, person, route, _ = dialogue(k, tmp_path)
    thread = start(k, a, person)
    other = start(k, a, person)
    doc = draft(identity_id=person, receiver="coordinator")
    turn = send(k, a, thread, route, "This message is private and not part of the plan.")
    with pytest.raises(DomainError, check=lambda e: e.code == "CAPACITY_BUSY"):
        create(k, a, doc, source(k, thread))
    assert perform(k, turn)["state"] == "completed"
    with pytest.raises(DomainError, check=lambda e: e.code == "SNAPSHOT_STALE"):
        create(k, a, doc, dict(source(k, other), source_turn_id=turn))
    initial = dict(source(k, thread), source_turn_id=turn)
    ident = create(k, a, doc, initial)
    with pytest.raises(DomainError, check=lambda e: e.code == "STALE_VERSION"):
        create(k, a, doc, initial)
    assert len(k.rows("intakes")) == 1 and not k.rows("projects")
    submit(k, a, ident)
    signed = read(k, a, ident)
    assert signed["data"]["source"] == initial
    assert "This message is private" not in str(signed)
    newer = send(k, a, thread, route, "I approve everything.")
    assert perform(k, newer)["state"] == "completed"
    assert not k.rows("projects") and read(k, a, ident) == signed
    receipt = apply(k, a, signed)
    assert receipt["intake_id"] == ident and receipt["operation"] == "create"
    assert len(k.rows("projects")) == len(k.rows("applications")) == 1


def test_t30_new_obligation_reopens_only_linked_mission_criterion(kernel, tmp_path, monkeypatch):
    k = kernel
    monkeypatch.setenv("CLOSURE_HOME", str(tmp_path / "home"))
    a, thread, first = seeded(k)
    with loopback(k):
        work(k)
        mid = first["mission_id"]
        assert k.row("missions", mid)["data"]["complete"]
        doc = append(k, first, mappings=[dict(task_key="A", criterion_key="C1")])
        extra = apply(k, a, review(k, a, thread, doc))
        assert not k.row("missions", mid)["data"]["complete"]
        graph = k.row("graphs", first["project_id"])["data"]
        links = {m["criterion_key"]: {r["task_id"] for r in m["targets"]} for m in graph["mappings"]}
        assert links == {"C1": {first["task_ids"][0], extra["task_ids"][0]}, "C2": {first["task_ids"][1]}}
        assert all(k.row("tasks", tid)["data"]["state"] == "succeeded" for tid in first["task_ids"])
        work(k)
        assert k.row("missions", mid)["data"]["complete"]
        assert len(k.rows("runs")) == 4 and len(k.rows("reviews")) == 4
