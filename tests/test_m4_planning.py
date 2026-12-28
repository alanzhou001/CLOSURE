"""T29. Exercise the same queue and dispatch path without a provider connection."""

from datetime import timedelta
import json

import httpx
import pytest

from closure import dialogue, planner_gateway
from closure.contract import check
from closure.core import DomainError, stamp, uid
from tests.test_m4_connections import data, frames, perform
from tests.test_m4_identity import identity
from tests.test_m4_intakes import draft, create, read, counts
from tests.test_m4_model_access import models, link, check_link

GOAL = "请统计所附样本并给出可追溯短报告。统计口径待确认，请先问我。"
ANSWER = "对 x 列计算算术平均数，保留一位小数，同时报告样本数与和。"
COMMENT = "保留我修改的项目名，并在任务 B 中注明均值来自 A。"
REVISED = "均值复核（修订）"


def plan_answer(content):
    if not content["clarification"]:
        return dict(kind="question", question="请确认统计列与计算口径。")
    doc = draft()
    for item in doc["tasks"]:
        item.pop("assignee_id")
        item["executor"] = "assigned"
    if content["feedback"]:
        doc["tasks"][1]["objective"] = "引用 A 的样本数和均值"
    return dict(
        kind="proposal",
        project_name=content["project_name"] or "均值汇报",
        limit=2,
        tasks=doc["tasks"],
        criteria=doc["criteria"],
        note="只使用本地统计和可追溯报告。",
    )


def setup(k, tmp, mode="coordinator", *, override=None, clarified=False):
    async def handle(req):
        packet = json.loads(req.content)
        if packet["messages"][0]["content"] == planner_gateway.PROMPT:
            content = json.loads(packet["messages"][1]["content"])
            reply = plan_answer(content)
            if override:
                reply = override(reply)
            answer = reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)
        else:
            answer = "OK"
        return httpx.Response(200, content=data(frames(answer, model=packet["model"])))

    a, calls, h = models(k, tmp, handle)
    c = link(k, a, h, max_calls=9)
    assert perform(k, check_link(k, a, c))["state"] == "completed"
    person = identity(k, "青桐", mode == "coordinator")
    identity(k, "PRIVATE_OTHER")
    k.command("identity.route", dict(identity_id=person, primary_id=c, backup_id=None), 1, a)
    space = None
    if mode == "space":
        space = k.command("space.create", dict(name="PRIVATE_SPACE"), actor=a)["resource"]["id"]
        k.command("space.contact", dict(space_id=space, identity_id=person), 1, a)
    full = draft(
        receiver=mode,
        identity_id=person,
        space_id=space,
        project_name="",
        goal=GOAL,
        tasks=[],
        criteria=[],
        clarification=ANSWER if clarified else "",
    )
    return a, c, calls, create(k, a, full)


def test_t29_t39_larger_material_is_not_extra_permission_to_send(kernel, tmp_path):
    from tests.test_m4_intakes import file
    from closure import knowledge

    k = kernel
    a, c, calls, i = setup(k, tmp_path)
    row = read(k, a, i)
    material = file("x\n" + "1\n" * 4095)
    assert len(material["text"].encode()) == knowledge.INTAKE_BYTES
    with pytest.raises(DomainError):
        knowledge.conversation_file(material)
    with pytest.raises(DomainError):
        knowledge.conversation_file(file("列" * 2731), intake=True)
    revised = row["draft"] | dict(material=material)
    k.command("intake.save", dict(intake_id=i, draft=revised), row["version"], a)
    quote = estimate(k, a, i, c)
    assert len(calls) == 1
    packet = json.loads(quote["messages"][-1]["content"])
    assert packet["file"] == dict(name=material["name"], bytes=8192, body_omitted=True)
    assert read(k, a, i)["draft"]["material"] == material


def estimate(k, a, i, c):
    return check("PlanningQuote", k.atomic(lambda tx: planner_gateway.quote(tx, i, c), a))


def request(k, a, i, c, *, q=None, **kw):
    q = q or estimate(k, a, i, c)
    p = {f: q[f] for f in ("intake_id", "connection_id", "scope_digest", "ceiling_micro_usd")}
    return k.command("intake.plan", p, q["version"], a, **kw)["resource"]["id"]


def binding(q):
    p = q["review"]
    return dict(
        proposal_id=p["id"],
        intake_id=q["intake_id"],
        intake_version=q["version"],
        **{k: p["data"][k] for k in ("digest", "baseline", "graph_revision")},
    )


@pytest.mark.parametrize("mode", ["coordinator", "space", "agent"])
def test_t29_question_answer_revision_diff_and_accounting(kernel, tmp_path, mode, record_property):
    k = kernel
    a, c, calls, i = setup(k, tmp_path, mode)
    initial = counts(k)
    q = estimate(k, a, i, c)
    assert q == estimate(k, a, i, c) and len(calls) == 1
    assert "PRIVATE_" not in str(q) and "private-fixture" not in str(q) and "青桐" in str(q)
    assert {x["name"] for x in q["candidates"] if not x["eligible"]} >= {"external", "model.execute"}
    key = uid()
    t = request(k, a, i, c, q=q, key=key)
    assert request(k, a, i, c, q=q, key=key) == t
    assert perform(k, t)["state"] == "completed"
    assert perform(k, t)["state"] == "completed" and len(calls) == 2
    row = read(k, a, i)
    assert row["data"]["state"] == "clarifying" and "口径" in row["question"] and row["review"] is None
    with pytest.raises(DomainError):
        request(k, a, i, c)
    edited = row["draft"] | dict(clarification=ANSWER)
    k.command("intake.save", dict(intake_id=i, draft=edited), row["version"], a)
    assert perform(k, request(k, a, i, c))["state"] == "completed"
    row = read(k, a, i)
    p = row["review"]
    assert p["data"]["number"] == 1 and p["data"]["origin"] == "model"
    assert p["draft"]["limit"] == 2 and p["draft"]["tasks"][1]["depends_on"] == ["A"]
    assert p["draft"]["tasks"][0]["assignee_id"] == row["data"]["identity_id"]
    returned = dict(binding(row), comment=COMMENT, draft=row["draft"] | dict(project_name=REVISED))
    k.command("proposal.return", returned, p["version"], a)
    assert perform(k, request(k, a, i, c))["state"] == "completed"
    new = read(k, a, i)
    v2 = new["review"]
    assert v2["data"]["number"] == 2 and v2["comment"] == COMMENT
    assert v2["draft"]["project_name"] == REVISED and "/project_name" in v2["diff"]
    assert "/tasks/1/objective" in v2["diff"] and v2["data"]["digest"] != p["data"]["digest"]
    assert read(k, a, i, p["id"])["review"]["draft"] == p["draft"]
    assert new["initial"]["goal"] == GOAL and len(calls) == 4 and COMMENT in str(calls[-1])
    total = counts(k)
    assert total == initial | {"_m2_calls": 4, "turns": 4}
    record_property(
        "commission",
        dict(
            mode=mode,
            before=initial,
            after=total,
            intake=i,
            original=new["initial"],
            v1=p,
            v2=v2,
            calls=[dict(id=t["id"], data=t["data"]) for t in k.rows("turns")],
        ),
    )
    turns = [t["data"] for t in k.rows("turns") if t["data"].get("intake_id") == i]
    assert len(turns) == 3 and all(
        t["receipt"] and t["dispatched"] and t["purpose"] == "planning" for t in turns
    )
    assert sum(t["ceiling_micro_usd"] for t in turns) == 15000
    assert GOAL not in str(k.events()) and not k.rows("applications")


@pytest.mark.parametrize(
    "case", ["fake", "tool", "cycle", "greater", "extra", "duplicate", "surrogate", "ignored"]
)
def test_t29_untrusted_model_never_writes_a_partial_plan(kernel, tmp_path, case):
    def bad(p):
        if case == "fake":
            p["tasks"][0]["executor"] = uid()
        if case == "tool":
            p["tasks"][1]["method"] = "external"
        if case == "cycle":
            p["tasks"][0]["depends_on"] = ["B"]
        if case == "greater":
            p["limit"] = 99
        if case == "extra":
            p["command"] = "approve"
        if case == "duplicate":
            return '{"kind":"question","question":"One?","question":"Two?"}'
        if case == "surrogate":
            return '{"kind":"question","question":"\\ud800"}'
        if case == "ignored":
            return plan_answer(dict(clarification=ANSWER, feedback="", project_name=""))
        return p

    k = kernel
    a, c, calls, i = setup(k, tmp_path, override=bad, clarified=case != "ignored")
    before = read(k, a, i)
    t = request(k, a, i, c)
    output = perform(k, t)
    assert output["state"] == "failed" and output["dispatched"] and output["receipt"]
    q = read(k, a, i)
    assert q["last_error"] and q["draft"] == before["draft"] and q["review"] is None
    assert not k.rows("proposals") and not k.rows("projects") and len(calls) == 2
    assert len(k.settings.models.book()) == 2 and not k.rows("approvals")


@pytest.mark.parametrize("case", ["expired", "recipient", "connection", "cancel", "clock", "quote"])
def test_t29_revalidate_scope_before_send_and_block_replay(kernel, tmp_path, case):
    k = kernel
    a, c, calls, i = setup(k, tmp_path, "space")
    row = read(k, a, i)
    if case == "expired":
        now = k.atomic(lambda tx: tx.now)
        doc = row["draft"] | dict(valid_until=stamp(now + timedelta(minutes=1)))
        k.command("intake.save", dict(intake_id=i, draft=doc), row["version"], a)
    q = estimate(k, a, i, c)
    if case == "quote":
        k.command(
            "intake.save",
            dict(intake_id=i, draft=row["draft"] | dict(goal="different")),
            row["version"],
            a,
        )
        with pytest.raises(DomainError) as e:
            request(k, a, i, c, q=q)
        assert e.value.code == "STALE_VERSION" and len(calls) == 1 and not k.rows("proposals")
        return
    t = request(k, a, i, c, q=q)
    if case == "expired":
        k.settings.clock = lambda: now + timedelta(minutes=2)
    elif case == "recipient":
        space = k.rows("spaces")[0]
        k.command("space.contact", dict(space_id=space["id"], identity_id=None), space["version"], a)
    elif case == "connection":
        k.command("connection.revoke", dict(connection_id=c), k.row("connections", c)["version"], a)
    elif case == "cancel":
        k.command("intake.cancel", dict(intake_id=i, turn_id=t), 1, a)
    elif case == "clock":
        k.atomic(dialogue.recover)
    result = perform(k, t)
    assert result["state"] in ("failed", "cancelled") and not result["dispatched"]
    assert len(calls) == len(k.settings.models.book()) == 1 and not k.rows("proposals")


@pytest.mark.parametrize("mode", ["restore", "missing", "reinstate", "forbidden"])
def test_t29_manual_task_criteria_order_and_limit_survive_return(kernel, tmp_path, mode):
    def alter(response):
        if response["tasks"][-1]["objective"].startswith("引用"):
            if mode == "missing":
                response["tasks"][1]["key"] = "C"
            if mode == "forbidden":
                response["tasks"][1]["method"] = "shell"
        return response

    k = kernel
    a, c, calls, i = setup(k, tmp_path, clarified=True, override=alter)
    assert perform(k, request(k, a, i, c))["state"] == "completed"
    row = read(k, a, i)
    changed = row["draft"]
    changed["limit"] = 3
    changed["tasks"][1]["objective"] = "由我指定的结果说明"
    changed["criteria"][0]["text"] = "计算和证据一致"
    changed["criteria"].reverse()
    if mode == "reinstate":
        changed["tasks"].pop()
        changed["criteria"].pop(0)
    k.command(
        "proposal.return", dict(binding(row), comment=COMMENT, draft=changed), row["review"]["version"], a
    )
    result = perform(k, request(k, a, i, c))
    q = read(k, a, i)
    assert len(calls) == 3 and not k.rows("projects")
    if mode == "restore":
        assert result["state"] == "completed" and q["review"]["data"]["number"] == 2
        assert q["review"]["draft"]["criteria"] == changed["criteria"] and q["draft"]["limit"] == 3
        assert q["draft"]["tasks"][1]["objective"] == "由我指定的结果说明"
    else:
        assert result["state"] == "failed" and q["draft"] == changed and q["last_error"]
        assert len(k.rows("proposals")) == 1 and q["review"]["data"]["state"] == "returned"


def test_t29_expiry_during_result_commit_records_receipt_without_replaying(kernel, tmp_path, monkeypatch):
    k = kernel
    a, c, calls, i = setup(k, tmp_path, clarified=True)
    now = k.atomic(lambda tx: tx.now)
    q = read(k, a, i)
    doc = q["draft"] | dict(valid_until=stamp(now + timedelta(minutes=1)))
    k.command("intake.save", dict(intake_id=i, draft=doc), q["version"], a)
    work = request(k, a, i, c)
    accept = planner_gateway.accept

    def expire_on_commit(tx, turn, answer):
        accept(tx, turn, answer)
        monkeypatch.setattr(k.settings, "clock", lambda: now + timedelta(minutes=2))

    monkeypatch.setattr(planner_gateway, "accept", expire_on_commit)
    result = perform(k, work)
    assert result["state"] == "cancelled" and result["receipt"] and result["dispatched"]
    assert not k.rows("proposals") and not k.rows("projects")
    assert all(row["data"]["state"] == "confirmed" for row in k.rows("_m2_calls"))
    assert perform(k, work) == result and len(calls) == 2
