"""T31–T38, T43. Full HTTP worker, real storage and bounded synthetic transport."""

from datetime import timedelta
import json

import httpx
import pytest

from closure import crew_tools as tools, runner, model_access
from closure.core import DomainError, stamp, uid
from tests.test_m4_apply import loopback
from tests.test_m4_connections import perform, data, frames
from tests.test_m4_conversation_projects import command
from tests.test_m4_intakes import draft, file, create, submit, read
from tests.test_m4_model_access import models, link, check_link

EXAMPLE = "code,batch,start,end,measure\na,X,1,2,kg\nb,X,12,22,g\nb,X,12,22,g\nc,Y,,0,g\nd,X,99,20,g\nd,X,10,30,g\n"


def work(k, text=EXAMPLE, **changes):
    until = k.atomic(lambda tx: stamp(tx.now + timedelta(hours=1)))
    d = draft(goal="按组核对变化，撰写一页说明", project_name="变动核对", material=file(text))
    for t, c, m in zip(d["tasks"], d["criteria"], ["compare", "synthesis"], strict=True):
        c.update(text=tools.METHODS[m])
        t.update(method=m, objective=tools.METHODS[m])
    d.update(
        orchestration=dict(
            mode="auto",
            objective="balanced",
            max_micro_usd=80000,
            max_calls=12,
            until=until,
            retries=1,
            allow_backup=False,
            pool=[],
            columns=text.splitlines()[0].split(","),
        )
        | changes
    )
    return d


def offline_observations(item):
    """An offline model double. Paid runs use only the provider's original answer."""
    from decimal import Decimal

    codes = []
    for row in tools.group_rows(item["method"], item["evidence"]):
        delta = Decimal(row["delta"])
        kind = "up" if delta > 0 else "down" if delta < 0 else "flat"
        flag = "full" if not row["missing"] else "gap"
        codes.append(f"{kind}/{flag}" if row["n"] else "empty")
    return dict(signals=codes) if codes else {}


def fixture(
    k, root, mp, *, wrong=0, intercept=None, providers=("deepseek-flash", model_access.NANO), **extra
):
    mp.setenv("CLOSURE_HOME", str(root / "home"))

    async def response(request):
        nonlocal wrong
        p = json.loads(request.content)
        msg = p["messages"][-1]["content"]
        answer = "OK"
        if msg != "Reply with exactly OK.":
            req = json.loads(msg)
            if intercept:
                intercepted = await intercept(req)
                if intercepted:
                    return intercepted
            if "allowed" in req:
                answer = json.dumps(req["allowed"])
            else:
                value = req["value"]
                if wrong:
                    wrong -= 1
                    value = "999"
                answer = json.dumps(
                    dict(
                        value=value,
                        receipt=req["receipt"],
                        finding="合成说明，引用 " + value + " " + req["feedback"],
                        **offline_observations(req),
                    )
                )
        return httpx.Response(200, content=data(frames(answer, model=p["model"])))

    a, calls, h = models(k, root, response, **extra)
    people = []
    for role, model in zip(["数据计算", "撰写报告"], providers, strict=True):
        c = link(k, a, h, model, alias=role, max_calls=12)
        assert perform(k, check_link(k, a, c))["state"] == "completed"
        token = k.command("identity.create", dict(name=role, role=role, coordinator=False), actor=a)[
            "resource"
        ]["id"]
        k.command("identity.route", dict(identity_id=token, primary_id=c, backup_id=None), 1, a)
        people.append(token)
    return a, calls, people


def propose(k, a, doc=None):
    i = create(k, a, doc or work(k))
    submit(k, a, i)
    return read(k, a, i)


def approve(k, a, q, **opts):
    body = dict(command(q), execution_digest=q["review"]["execution_digest"])
    return k.command("proposal.approve_apply", body, q["review"]["version"], a, **opts)


def test_t31_t34_t35_t36_http_paid_assignment(kernel, tmp_path, monkeypatch):
    k = kernel
    a, calls, people = fixture(k, tmp_path, monkeypatch)
    q = propose(k, a)
    packet = q["review"]
    assert [p["identity_id"] for p in packet["work"]["assignments"]] == people
    assert packet["work"]["calls"] == 8 and packet["work"]["micro"] == 40000
    with pytest.raises(DomainError, match="单独核对"):
        k.command("proposal.approve_apply", command(q), packet["version"], a)
    assert approve(k, a, q, preview=True)["valid"] and not k.rows("tasks")
    key = uid()
    result = approve(k, a, q, key=key)
    assert approve(k, a, q, key=key) == result
    assert len(calls) == 2 and len(k.rows("teams")) == 1
    with loopback(k):
        runner.tick(k, True)
    assert [(t["data"]["state"], t["data"]["blocked_reason"]) for t in k.rows("tasks")] == [
        ("succeeded", None)
    ] * 2
    assert [p for p, _ in calls[2:]] == ["deepseek"] * 2 + ["openai"] * 2
    assert "1030" in str(calls[-1]) and "code,batch" not in str(calls[-1])
    assert all(r["meta"]["mode"] == "managed" for r in k.rows("runs"))
    app = k.rows("applications")[0]
    [msg] = app["meta"]["inbox"]
    assert msg["read_at"] and msg["accepted_at"] and msg["replied_at"]
    assert len(k.rows("_m2_calls")) == 6


def decide(k, a, record, action="accept", tid=None, comment="", **kw):
    payload = dict(
        application_id=record["application_id"],
        action=action,
        task_id=tid,
        comment=comment,
        digest=record["digest"],
    )
    return k.command("delivery.decide", payload, record["version"], a, **kw)


def test_t32_t38_final_decision_and_minimal_rework(kernel, tmp_path, monkeypatch):
    k = kernel
    a, calls, people = fixture(k, tmp_path, monkeypatch)
    q = propose(k, a)
    approve(k, a, q)

    def current():
        return read(k, a, q["intake_id"])["delivery"]

    assert current()["state"] == "executing"
    with pytest.raises(DomainError, match="EVIDENCE"):
        decide(k, a, current())
    with loopback(k):
        runner.tick(k, True)
        pending = current()
        assert pending["state"] == "submitted" and pending["held_calls"] == 4 and pending["calls"] == 4
        assert pending["estimated_micro"] > 0 and pending["trace"]
        assert all(z["current"] and z["receipt"] for z in pending["tasks"])
        assert not k.rows("missions")[0]["data"]["complete"]
        feedback = "注明重复样本。"
        tid = pending["tasks"][1]["task_id"]
        key = uid()
        receipt = decide(k, a, pending, "return", tid, feedback, key=key)
        assert receipt == decide(k, a, pending, "return", tid, feedback, key=key)
        assert current()["state"] == "executing"
        runner.tick(k, True)
        updated = current()
    assert updated["state"] == "submitted"
    assert len(k.rows("tasks")) == 3 and len(k.rows("runs")) == 3 and updated["calls"] == 6
    assert updated["tasks"][1]["task_id"] != tid and feedback in updated["tasks"][1]["output"]
    with pytest.raises(DomainError):
        decide(k, a, pending)
    with pytest.raises(DomainError):
        decide(k, a, updated, "return", updated["tasks"][1]["task_id"], feedback)
    decide(k, a, updated)
    assert current()["state"] == "accepted" and not current()["held_calls"]
    assert k.rows("missions")[0]["data"]["complete"]
    assert len(calls) == 8


@pytest.mark.parametrize("wrong", [1, 2])
def test_t32_t38_wrong_but_nonempty_and_finite(kernel, tmp_path, monkeypatch, wrong):
    k = kernel
    a, calls, _ = fixture(k, tmp_path, monkeypatch, wrong=wrong)
    q = propose(k, a)
    approve(k, a, q)
    with loopback(k):
        runner.tick(k, True)
    record = read(k, a, q["intake_id"])["delivery"]
    assert record["state"] == ("submitted" if wrong == 1 else "blocked")
    assert record["tasks"][0]["rounds"] == 2 and len(k.rows("reviews")) == (3 if wrong == 1 else 2)
    assert k.rows("reviews")[0]["data"]["status"] == "fail" and "返工" in str(calls[4])
    assert len(calls) == (8 if wrong == 1 else 6)
    assert not k.rows("missions")[0]["data"]["complete"]
    if wrong == 2:
        assert record["gaps"]
        with pytest.raises(DomainError):
            decide(k, a, record)


def test_t36_exactly_one_delegation_in_one_slot(kernel, tmp_path, monkeypatch):
    k = kernel
    k.settings.global_slots = k.settings.project_slots = 1
    a, calls, people = fixture(k, tmp_path, monkeypatch)
    doc = work(k, delegate=True)
    doc["limit"] = 5
    q = propose(k, a, doc)
    assert q["review"]["work"]["calls"] == 9
    approve(k, a, q)
    with loopback(k):
        runner.tick(k)
        [first] = k.rows("runs")
        [row] = k.rows("delegations")
        assert first["data"]["state"] == "yielded" and row["data"]["state"] == "waiting"
        assert not first["data"]["lease_until"] and "team.delegate" in str(calls[2])
        runner.tick(k, True)
        runner.tick(k, True)
    result = read(k, a, q["intake_id"])["delivery"]
    assert result["state"] == "submitted" and result["calls"] == 5
    assert [r["data"]["segment_kind"] for r in k.rows("runs")] == ["work", "work", "resume"]
    first, child, last = k.rows("runs")
    assert child["data"]["agent_id"] != last["data"]["agent_id"] == first["data"]["agent_id"]
    assert first["data"]["execution_round_id"] == last["data"]["execution_round_id"]
    assert len(k.rows("delegations")) == 1 and k.rows("delegations")[0]["data"]["state"] == "released"
    assert len(k.rows("_points")) == 1 and k.rows("_points")[0]["data"]["state"] == "consumed"
    assert result["trace"]


@pytest.mark.parametrize("error", ["depth", "cost", "forged", "self"])
def test_t36_no_lateral_spawn(kernel, tmp_path, monkeypatch, error):
    k = kernel

    async def intercept(req):
        allowed = req["allowed"]
        if allowed["tool"] == "team.delegate":
            allowed["arguments"]["depth" if error == "depth" else "child"] = 5
            return httpx.Response(200, content=data(frames(json.dumps(allowed), model=model_access.NANO)))

    a, calls, people = fixture(k, tmp_path, monkeypatch, intercept=intercept)
    doc = work(k, delegate=True, retries=0)
    if error in ("cost", "self"):
        if error == "cost":
            doc["orchestration"]["max_calls"] = 4
        else:
            for t in doc["tasks"]:
                t["assignee_id"] = people[0]
        with pytest.raises(DomainError):
            propose(k, a, doc)
        assert len(calls) == 2 and not k.rows("tasks")
    else:
        q = propose(k, a, doc)
        approve(k, a, q)
        with loopback(k):
            runner.tick(k, True)
        assert len(k.rows("runs")) == 1 and not k.rows("delegations")
        assert k.rows("runs")[0]["data"]["state"] == "failed" and len(calls) == 3


def test_t37_parallel_branch_isolation_and_merge(kernel, tmp_path, monkeypatch):
    import threading
    import asyncio

    k = kernel
    barrier = threading.Barrier(2, timeout=5)

    async def intercept(req):
        if req.get("allowed", {}).get("tool") == "table.difference":
            await asyncio.to_thread(barrier.wait)

    a, calls, people = fixture(k, tmp_path, monkeypatch, intercept=intercept)
    d = work(k)
    d["tasks"][0]["assignee_id"] = people[0]
    d["tasks"].insert(1, dict(d["tasks"][0], key="AA", assignee_id=people[1]))
    d["tasks"][2]["depends_on"] = ["A", "AA"]
    d["limit"] = 6
    q = propose(k, a, d)
    assert [x["start_ms"] for x in q["review"]["work"]["assignments"]][:2] == [0, 0]
    approve(k, a, q)
    with loopback(k):
        runner.tick(k, True)
    packet = read(k, a, q["intake_id"])["delivery"]
    assert packet["state"] == "submitted", packet["gaps"]
    assert len(k.rows("runs")) == len(set(r["meta"]["workspace"] for r in k.rows("runs"))) == 3
    runs = k.rows("runs")
    assert max(r["meta"]["started_at"] for r in runs[:2]) < min(r["meta"]["ended_at"] for r in runs[:2])
    last = next(t for t in packet["tasks"] if t["key"] == "B")
    outcomes = json.loads(last["output"])["evidence"]["references"]
    assert [v["selection"]["selected"] for v in outcomes] == [True, False]
    assert len(packet["inbox"]) == 2 and all(m["verified_at"] for m in packet["inbox"])
    assert len(k.rows("messages")) == 7 and len(calls) == 8
    assert len({m["artifact"]["id"] for m in packet["inbox"]}) == 2
    assert len({e["id"] for e in k.rows("_proofs")}) == 3
    assert not k.rows("missions")[0]["data"]["complete"]


def test_t32_t35_stale_source_preserves_history_and_no_author_review(kernel, tmp_path, monkeypatch):
    from closure import verification

    k = kernel
    a, calls, people = fixture(k, tmp_path, monkeypatch)
    q = propose(k, a)
    approve(k, a, q)
    with loopback(k):
        runner.tick(k, True)
    view = read(k, a, q["intake_id"])["delivery"]
    first = k.rows("runs")[0]
    for author in (people[0], first["data"]["agent_id"]):
        assert not k.atomic(lambda tx: verification.independent(tx, first, author))
    assert k.atomic(lambda tx: verification.independent(tx, first, verification.VERIFIER))
    decide(k, a, view)
    assert read(k, a, q["intake_id"])["delivery"]["state"] == "accepted"

    def invalidate(tx):
        item = next(r for r in tx.all("artifacts") if not r["data"]["run_id"])
        tx.touch(item)["data"].update(stale=True)

    k.atomic(invalidate)
    from closure.goals import refresh

    k.atomic(lambda tx: refresh(tx, tx.all("projects")[0]["id"]))
    packet = read(k, a, q["intake_id"])["delivery"]
    assert packet["state"] == "stale" and not packet["summary"]
    assert all(not t["current"] for t in packet["tasks"])
    assert len(k.rows("reviews")) == 2 and not k.rows("missions")[0]["data"]["complete"]
    assert not k.rows("missions")[0]["data"]["accepted_keys"]


def test_t31_t35_t38_stop_fences_old_work_and_unknown_cost(kernel, tmp_path, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    import asyncio

    k = kernel
    starting = threading.Event()
    ending = threading.Event()

    async def intercept(req):
        starting.set()
        await asyncio.to_thread(ending.wait, 5)

    a, calls, _ = fixture(k, tmp_path, monkeypatch, intercept=intercept)
    q = propose(k, a)
    approve(k, a, q)
    with loopback(k), ThreadPoolExecutor(1) as pool:
        future = pool.submit(runner.tick, k)
        try:
            assert starting.wait(5)
            decide(k, a, read(k, a, q["intake_id"])["delivery"], "stop")
        finally:
            ending.set()
        future.result(10)
        runner.tick(k, True)
    report = read(k, a, q["intake_id"])["delivery"]
    assert report["state"] == "stopped" and report["committed_micro"] == 5000
    assert len(calls) == 3 and not report["held_calls"]
    assert not k.rows("reviews") and len(k.rows("artifacts")) == 1
    assert all(r["data"]["state"] == "cancelled" for r in k.rows("runs"))


def test_t34_backup_explicit_reprobe_and_ledger_isolation(kernel, tmp_path, monkeypatch):
    k = kernel
    a, calls, people = fixture(k, tmp_path, monkeypatch, providers=("deepseek-flash",) * 2)
    one, two = k.rows("connections")
    k.command(
        "identity.route", dict(identity_id=people[0], primary_id=one["id"], backup_id=two["id"]), 2, a
    )
    # Exhaust the first connection with a revised ceiling. Retain genuine receipts.
    from tests.test_m4_model_access import settings

    h = {"deepseek": one["data"]["credential_ref"]}
    k.command(
        "connection.configure",
        settings(k, h, alias=one["data"]["alias"], connection_id=one["id"], max_calls=1),
        one["version"],
        a,
    )
    doc = work(k, pool=[people[0]], retries=0)
    with pytest.raises(DomainError):
        propose(k, a, doc)
    doc["orchestration"]["allow_backup"] = True
    q = propose(k, a, doc)
    assert all(r["route"] == "backup" for r in q["review"]["work"]["assignments"])
    approve(k, a, q)
    with loopback(k):
        runner.tick(k, True)
    assert read(k, a, q["intake_id"])["delivery"]["state"] == "submitted"
    assert len([r for r in k.rows("turns") if r["meta"].get("step") == "reprobe"]) == 2
    assert [r["calls"] for r in k.atomic(model_access.catalog, a)["connections"]] == [1, 7]
    assert len(calls) == 8


def test_t43_cross_project_shared_resource_and_capacity(kernel, tmp_path, monkeypatch):
    from closure import decision, verification

    k = kernel
    a, calls, people = fixture(k, tmp_path, monkeypatch)
    jobs = []
    for _ in range(2):
        doc = work(k, retries=0, pool=[people[0]])
        doc["tasks"] = doc["tasks"][:1]
        doc["criteria"] = doc["criteria"][:1]
        q = propose(k, a, doc)
        jobs.append(approve(k, a, q))
    runner.bind_commission_workers(k)
    assert len(k.atomic(decision.schedule)) == 1
    assert not k.atomic(decision.schedule)
    assert "CAPACITY_BUSY" in [x["data"]["reason"] for x in k.rows("decisions")]
    k.settings.verification_slots = 0
    with loopback(k):
        runner.tick(k, True)
        assert len([r for r in k.rows("tasks") if r["data"]["state"] == "verifying"]) == 2
        k.settings.verification_slots = 1
        assert k.atomic(verification.autocheck) == 1
        assert [r["data"]["state"] for r in k.rows("tasks")].count("succeeded") == 1
        assert k.atomic(verification.autocheck) == 1
    assert all(app["data"]["delivery_state"] == "submitted" for app in k.rows("applications"))


def test_t34_snapshot_mcp_has_no_file_selector_and_rechecks_after_revocation(monkeypatch):
    from closure import mcp_reader as reader, mcp_adapter as mcp
    from closure.core import digest
    from hashlib import sha256

    assert digest(reader.SNAPSHOT) == mcp.SNAPSHOT_PIN
    marker = uid()
    source = f'编号,班组\n"{marker}",青\n'
    pin = sha256(source.encode()).hexdigest()
    assert mcp.read_snapshot(source, authorize=lambda stage, sha: None)[0] == [
        ["编号", "班组"],
        [marker, "青"],
    ]
    forged = {"text": source, "sha256": pin, "path": "/private"}
    with pytest.raises(ValueError):
        reader.snapshot(forged)
    with pytest.raises(ValueError):
        reader.snapshot({"text": source + "x", "sha256": pin})
    for point in ("call", "result", "probe"):
        seen = []

        def auth(stage, sha):
            assert sha == pin
            seen.append(stage)
            if point == stage:
                raise PermissionError("revoked")

        with pytest.raises(PermissionError):
            mcp.read_snapshot(source, authorize=auth)
        assert seen[-1] == point
    monkeypatch.setattr(mcp, "_open", lambda **kw: pytest.fail("unauthorized launch"))
    with pytest.raises(mcp.MCPError):
        mcp.read_snapshot(source, authorize=lambda *a: False)


def test_t34_t39_snapshot_capacity_and_utf8_bytes():
    from closure import knowledge, mcp_adapter as mcp, mcp_reader as reader

    assert reader.SNAPSHOT_BYTES == knowledge.INTAKE_BYTES
    source = "x\n" + "一\n" * 2047 + "a\n"
    assert len(source.encode()) == reader.SNAPSHOT_BYTES
    phases = []
    rows, _ = mcp.read_snapshot(source, authorize=lambda step, sha: phases.append(step))
    assert rows == [["x"]] + [["一"]] * 2047 + [["a"]]
    assert phases == ["probe", "call", "result"]
    with pytest.raises(mcp.MCPError, match="MCP_ARGUMENTS"):
        mcp.read_snapshot(source + "a", authorize=lambda *_: pytest.fail("too large"))
    with pytest.raises(mcp.MCPError, match="MCP_DENIED") as err:
        mcp.read_snapshot(source, authorize=lambda step, sha: False if step == "result" else None)
    assert err.value.sent


def test_t34_snapshot_timeout_keeps_partial_send_and_never_replays(monkeypatch):
    from closure import mcp_adapter as mcp
    import time

    proc = mcp._open(inline=True)
    session = mcp._Session(proc, time.monotonic() + 3, None, inline=True)
    sent = []

    def short_write(fd, part):
        sent.append(bytes(part))
        if len(sent) == 2:
            session.deadline = 0
        return 32

    try:
        monkeypatch.setattr(mcp.os, "write", short_write)
        with pytest.raises(mcp.MCPError, match="MCP_TIMEOUT") as err:
            session._write("tools/call", dict(name="read_snapshot", arguments={"text": "v" * 8192}), 5)
        assert err.value.sent and len(sent) == 2 and len(sent[0]) == len(sent[1]) == 512
        assert sent[0][32:] == sent[1][:-32]
    finally:
        mcp._close(proc)


def test_t36_limited_member_expiry_and_long_term_priority(kernel, tmp_path, monkeypatch):
    from closure import execution

    k = kernel
    a, calls, people = fixture(k, tmp_path, monkeypatch)
    c = k.rows("connections")[0]["id"]
    doc = work(k, retries=0, temporary_connection_id=c)
    plan = propose(k, a, doc)
    assert all(p["identity_id"] in people for p in plan["review"]["work"]["assignments"])
    for ident in people:
        k.command("identity.route", dict(identity_id=ident, primary_id=None, backup_id=None), 2, a)
    with pytest.raises(DomainError):
        approve(k, a, plan)
    assert not k.rows("projects")
    plan = propose(k, a, doc)
    assert not any(p["identity_id"] for p in plan["review"]["work"]["assignments"])
    assert len(k.rows("identities")) == 2
    approve(k, a, plan)
    temp = k.rows("identities")[-1]
    i = temp["id"]
    assert temp["data"]["temporary_until"] == doc["orchestration"]["until"]
    for cmd, payload, v in [
        ("identity.revise", dict(identity_id=i, name="steal", role="role", coordinator=True), 1),
        ("identity.route", dict(identity_id=i, primary_id=c, backup_id=None), 1),
        ("space.contact", dict(space_id=k.rows("spaces")[0]["id"], identity_id=i), 1),
        ("conversation.open", dict(identity_id=i, space_id=None, max_calls=2, max_micro_usd=10000), None),
    ]:
        with pytest.raises(DomainError) as err:
            k.command(cmd, payload, v, a)
        assert err.value.code == "SCOPE_DENIED"
    with loopback(k):
        runner.tick(k, True)
    d = read(k, a, plan["intake_id"])["delivery"]
    assert d["state"] == "submitted" and d["calls"] == 4
    decide(k, a, d)
    after = k.atomic(lambda tx: tx.now + timedelta(hours=2))
    k.settings.clock = lambda: after
    k.atomic(execution.sweep)
    assert all(p["data"]["state"] == "archived" for p in k.rows("agents"))
    assert len(k.rows("reviews")) == 2 and len(k.rows("_m2_calls")) == 6
    assert k.rows("applications")[0]["meta"]["decisions"][-1]["action"] == "accept"


def test_t33_t37_graph_changes_require_fresh_authority(kernel, tmp_path, monkeypatch):
    from closure import presets

    k = kernel
    a, calls, _ = fixture(k, tmp_path, monkeypatch)
    q = propose(k, a)
    approve(k, a, q)
    project = k.rows("projects")[0]
    graph = k.rows("graphs")[0]
    g = graph["data"]
    body = presets.revise(
        project,
        g["criteria_version"],
        [],
        mappings={i["criterion_key"]: i["targets"] for i in g["mappings"]},
        remove_edges=[
            {"from": {"task_id": e["from_task_id"]}, "to": {"task_id": e["to_task_id"]}}
            for e in g["edges"]
        ],
    )
    with pytest.raises(DomainError) as err:
        k.command("graph.revise", body, project["version"], a)
    assert err.value.code == "APPROVAL_STALE"
    assert k.rows("graphs") == [graph]
    with loopback(k):
        runner.tick(k, True)
    assert read(k, a, q["intake_id"])["delivery"]["state"] == "submitted" and len(calls) == 6


def test_t33_t43_approval_race_cannot_spend_another_teams_hold(kernel, tmp_path, monkeypatch):
    from tests.test_m4_model_access import allowance
    from tests.test_runtime_transactions import race

    k = kernel
    a, calls, _ = fixture(k, tmp_path, monkeypatch)
    account = k.rows("model_accounts")[0]
    k.command("account.configure", allowance(k, max_calls=10, max_micro_usd=50000), account["version"], a)
    q, r = [propose(k, a) for _ in range(2)]

    def attempt(plan):
        try:
            return bool(approve(k, a, plan))
        except DomainError as e:
            assert e.code in {"BUDGET_EXCEEDED", "APPROVAL_STALE", "STALE_VERSION"}
            return False

    assert sum(race(lambda: attempt(q), lambda: attempt(r))) == 1
    assert len(k.rows("projects")) == len(k.rows("teams")) == 1
    meter = k.atomic(model_access.catalog, a)
    assert (meter["held_calls"], meter["held_micro_usd"]) == (8, 40000)
    assert meter["calls"] == 2 and sum(c["held_calls"] for c in meter["connections"]) == 8
    c = k.rows("connections")[0]["id"]
    with pytest.raises(DomainError) as err:
        check_link(k, a, c)
    assert err.value.code == "BUDGET_EXCEEDED"
    [app] = k.rows("applications")
    with loopback(k):
        runner.tick(k, True)
    meter = k.atomic(model_access.catalog, a)
    assert meter["held_calls"] == 4 and meter["calls"] == 6
    d = read(k, a, app["data"]["intake_id"])["delivery"]
    decide(k, a, d)
    assert k.atomic(model_access.catalog, a)["held_calls"] == 0
    assert len(calls) == 6


def test_t35_revoke_after_cursor_aborts_untrusted_inbox(kernel, tmp_path, monkeypatch):
    from closure import views, coordination

    k = kernel
    observed = []

    async def intercept(req):
        if req.get("allowed", {}).get("tool") != "handoff.read":
            return

        def first(tx):
            run = next(r for r in tx.all("runs") if r["data"]["state"] == "running")
            page = views.page(tx, dict(limit=1), run)
            sub = coordination.subscription(tx, run)
            assert len(sub["members"]) == 2
            [item] = page["items"]
            assert page["next_cursor"] and item["data"]["refs"]
            msg = tx.get("messages", item["id"])
            for forged in (dict(msg, meta={}), dict(msg, data=dict(msg["data"], sender_id=uid()))):
                assert not coordination.visible(sub, forged)
            again = views.page(tx, dict(limit=1, cursor=page["next_cursor"]), run)
            assert again["items"][0]["id"] != item["id"]
            return run["id"], page["next_cursor"], sub["channel"], item["data"]["sender_id"]

        run, cursor, channel, sender = k.atomic(first)
        team = k.row("teams", channel)
        k.command(
            "team.member",
            dict(team_id=channel, agent_id=sender, role="离组", action="remove"),
            team["version"],
            a,
        )
        with pytest.raises(DomainError) as err:
            k.atomic(lambda tx: views.page(tx, dict(limit=1, cursor=cursor), tx.get("runs", run)))
        assert err.value.code in ("SCOPE_DENIED", "CURSOR_EXPIRED")
        observed.append(err.value.code)

    a, calls, _ = fixture(k, tmp_path, monkeypatch, intercept=intercept)
    q = propose(k, a)
    approve(k, a, q)
    with loopback(k):
        runner.tick(k, True)
    assert len(observed) == 1
    receipt = read(k, a, q["intake_id"])["delivery"]
    assert receipt["state"] != "submitted" and receipt["gaps"]
    assert len(calls) == 5


@pytest.mark.parametrize("kind", ["memo", "custom"])
def test_t32_only_assigned_human_may_clear_an_unsupported_claim(kernel, tmp_path, monkeypatch, kind):
    from tests.test_domain_transactions import review_for

    k = kernel
    owner, calls, _ = fixture(k, tmp_path, monkeypatch)
    doc = work(k, retries=0)
    doc["tasks"] = doc["tasks"][:1]
    doc["criteria"] = doc["criteria"][:1]
    if kind == "memo":
        doc["tasks"][0]["method"] = "memo"
        doc["criteria"][0]["text"] = tools.METHODS["memo"]
        doc["orchestration"]["columns"] = []
    else:
        doc["criteria"][0]["text"] = "结论适合未读过背景的读者"
    q = propose(k, owner, doc)
    approve(k, owner, q)
    with loopback(k):
        runner.tick(k, True)

    def receipt():
        return read(k, owner, q["intake_id"])["delivery"]

    review = k.rows("reviews")[-1]
    assert review["data"]["reviewer_kind"] == "human"
    assert review["data"]["status"] == "pending"
    assert not receipt()["tasks"][0]["current"] and not k.rows("missions")[0]["data"]["complete"]
    with pytest.raises(DomainError):
        decide(k, owner, receipt())
    payload = review_for(review)
    with pytest.raises(DomainError):
        k.command("review.submit", dict(payload, checks=[]), review["version"], owner)
    k.command("review.submit", payload, review["version"], owner)
    assert receipt()["state"] == "submitted" and not k.rows("missions")[0]["data"]["complete"]
    decide(k, owner, receipt())
    assert k.rows("missions")[0]["data"]["complete"] and len(calls) == 4


def test_t31_t32_nonempty_fabricated_prose_figure_with_valid_receipt():
    from closure import crosscheck

    policy = dict(columns=EXAMPLE.splitlines()[0].split(","))
    evidence = tools.difference(EXAMPLE, policy["columns"])
    report = dict(
        finding="本组差值为 1030 g。", value="1030", receipt="original", signals=["up/full", "empty"]
    )

    def verify(**changes):
        return crosscheck.verify(
            tools.artifact("compare", report | changes, "original", evidence),
            method="compare",
            policy=policy,
            source=EXAMPLE,
            inbox=[],
            receipt="original",
        )

    assert verify()
    assert not verify(finding="本组差值为 ９８７６５ g。")
    assert not verify(finding="本组差值为 -1030 g。")
    assert not verify(signals=["up/gap", "empty"])
    assert not verify(signals=["empty", "up/full"])
    assert not verify(signals=["down/full", "empty"])
    assert not verify(finding="X组有缺失记录")
    assert not verify(finding="但Ｘ 组中无法计算的行来自缺失项。")
    assert not verify(finding="甲组因记录缺失被排除。")
    assert not verify(value="10")
    evidence["rows"][0]["missing"] += 1
    assert not verify()


@pytest.mark.parametrize("method", ["compare", "synthesis"])
def test_t31_t32_header_digits_are_not_quantities_or_an_escape_hatch(method):
    from closure import crosscheck

    source = EXAMPLE.replace("batch", "cohort_aa79b4")
    policy = dict(columns=source.splitlines()[0].split(","))
    result = tools.difference(source, policy["columns"])
    inbox = [dict(method="compare", data=result, value="1030")]
    evidence = result if method == "compare" else dict(references=inbox)

    def accepted(finding):
        report = dict(finding=finding, value="1030", receipt="original", signals=["up/full", "empty"])
        return crosscheck.verify(
            tools.artifact(method, report, "original", evidence),
            method=method,
            policy=policy,
            source=source if method == "compare" else "",
            inbox=[] if method == "compare" else inbox,
            receipt="original",
        )

    assert accepted("按cohort_aa79b4分组，本组差值为 1030 g。")
    for figure in ("cohort_aa79b49", "Xcohort_aa79b4", "cohort_aa79b4-999", "９９９g", "999", "99.9"):
        assert not accepted("按 cohort_aa79b4 分组，差值为 " + figure)
    assert not crosscheck.supported_numbers("999", "compare", result, ["999"])


@pytest.mark.parametrize("slot", ["reader", "context"])
def test_t43_shared_tool_and_context_limits_are_global(kernel, tmp_path, monkeypatch, slot):
    from closure import decision, chat_gateway

    k = kernel
    a, _, people = fixture(k, tmp_path, monkeypatch)
    for i in people:
        doc = work(k, retries=0, pool=[i])
        doc.update(tasks=doc["tasks"][:1], criteria=doc["criteria"][:1])
        approve(k, a, propose(k, a, doc))
    runner.bind_commission_workers(k)
    if slot == "context":
        k.settings.work_context_bytes = chat_gateway.MAX_BODY
    else:
        k.settings.tool_slots["table.difference"] = 1
    assert len(k.atomic(decision.schedule)) == 1
    assert not k.atomic(decision.schedule)
    k.settings.tool_slots["table.difference"] = 2
    k.settings.work_context_bytes = chat_gateway.MAX_BODY * 2
    assert len(k.atomic(decision.schedule)) == 1


def test_t32_t36_archive_releases_one_team_and_retains_accepted_proof(kernel, tmp_path, monkeypatch):
    from closure import execution

    k = kernel
    owner, calls, _ = fixture(k, tmp_path, monkeypatch)
    first, second = [propose(k, owner, work(k, retries=0)) for _ in range(2)]
    approve(k, owner, first)
    with pytest.raises(DomainError) as stale:
        approve(k, owner, second)
    assert stale.value.code == "APPROVAL_STALE"
    second = propose(k, owner, work(k, retries=0))
    approve(k, owner, second)

    def view(q):
        return read(k, owner, q["intake_id"])["delivery"]

    decide(k, owner, view(first), "stop")
    k.atomic(execution.sweep)

    def team(q):
        return k.row("teams", view(q)["team_id"])["data"]

    assert team(first)["state"] == "archived" and all(v["left_at"] for v in team(first)["members"])
    assert team(second)["state"] == "active" and all(not v["left_at"] for v in team(second)["members"])
    assert sum(r["data"]["enabled"] for r in k.rows("workers")) == 2

    def retired(q):
        app = view(q)
        events = [
            event
            for event in k.events()
            if event["type"] == "worker.changed"
            and event["payload"]["state"] == "revoked"
            and event["payload"]["refs"]
            and event["payload"]["refs"][0]["id"] == app["application_id"]
        ]
        assert len({e["subject"]["id"] for e in events}) == len(events)
        for event in events:
            assert event["actor"]["kind"] == "kernel"
            assert event["payload"]["reason"] == "TEAM_RETIRED"
            batch, group = event["payload"]["refs"]
            assert batch["kind"] == "application" and batch["version"] == app["version"]
            assert group["kind"] == "team" and group["id"] == app["team_id"]
            assert not k.row("workers", event["subject"]["id"])["data"]["enabled"]
        return len(events)

    assert retired(first) == 2 and retired(second) == 0
    assert len(calls) == 2
    with loopback(k):
        runner.tick(k, True)
    assert len(calls) == 6 and view(second)["state"] == "submitted"
    decide(k, owner, view(second))
    k.atomic(execution.sweep)
    assert team(second)["state"] == "archived"
    assert view(second)["state"] == "accepted" and not view(second)["gaps"]
    assert not any(r["data"]["enabled"] for r in k.rows("workers"))
    assert all(p["data"]["state"] == "revoked" for p in k.rows("participations"))
    assert all(a["data"]["state"] == "archived" for a in k.rows("agents"))
    assert len(k.rows("identities")) == 2
    assert k.atomic(model_access.catalog, owner)["calls"] == 6
    with loopback(k):
        runner.tick(k, True)
    assert view(second)["state"] == "accepted" and len(calls) == 6
    assert retired(first) == 2 and retired(second) == 2


def test_t30_t31_t36_t37_ceo_team_append_reuses_project_but_not_terminal_rights(
    kernel, tmp_path, monkeypatch
):
    from closure import execution
    from tests.test_m4_conversation_projects import review, append
    from tests.test_m4_dialogue import start
    from tests.test_m4_identity import identity

    k = kernel
    owner, calls, people = fixture(k, tmp_path, monkeypatch)
    chief = identity(k, "CEO", True)
    thread = start(k, owner, chief)
    q = review(k, owner, thread, work(k, retries=0))
    first = k.row("applications", approve(k, owner, q)["resource"]["id"])["data"]
    with loopback(k):
        runner.tick(k, True)
    original = read(k, owner, q["intake_id"])["delivery"]
    assert original["state"] == "submitted"
    decide(k, owner, original)
    k.atomic(execution.sweep)
    prior = k.row("applications", original["application_id"])["data"]
    target = append(k, prior, after_task_ids=[original["tasks"][-1]["task_id"]])
    data = work(k, EXAMPLE.replace("a,X,1,2,kg", "a,X,1,4,kg"), retries=0)
    data.update(
        space_id=target["space_id"],
        space_name="",
        project_name=target["project_name"],
        target=dict(target["target"], executor_id=None),
    )
    next_plan = review(k, owner, thread, data)
    second = k.row("applications", approve(k, owner, next_plan)["resource"]["id"])["data"]
    assert first["project_id"] == second["project_id"] and first["team_id"] != second["team_id"]
    assert first["graph_revision"] + 1 == second["graph_revision"] and len(k.rows("projects")) == 1
    assert set(first["task_ids"]).isdisjoint(second["task_ids"])
    with loopback(k):
        runner.tick(k, True)
    updated = read(k, owner, next_plan["intake_id"])["delivery"]
    assert updated["state"] == "submitted"
    assert read(k, owner, q["intake_id"])["delivery"]["state"] == "accepted"
    assert {r["identity_id"] for r in updated["tasks"]} == set(people)
    assert {r["agent_id"] for r in original["tasks"]}.isdisjoint(r["agent_id"] for r in updated["tasks"])
    assert json.loads(updated["tasks"][0]["output"])["value"] == "3030"
    decide(k, owner, updated)
    assert len(calls) == 10 and len(k.rows("applications")) == 2 and len(k.rows("conversations")) == 1


@pytest.mark.parametrize("method", ["compare", "synthesis"])
def test_t31_t35_signal_inputs_are_just_selected_measurements(method):
    raw = "id,g,old,new,u\n1,A,1,2,kg\n2,B,,1,g\n3,B,30,10,g\n4,C,,12,g\n5,D,1,1,g\n"
    data = tools.difference(raw, ["id", "g", "old", "new", "u"])
    keep = dict(method="compare", data=data)
    skip = dict(method="compare", selection=dict(selected=False), data=data)
    evidence = data if method == "compare" else dict(references=[skip, keep, skip])
    args = tools.finding_messages(method, "解释差异", evidence, "1000", "test", "")
    packet = tools.unpack(args[1]["content"])
    assert packet["rows_for_signals"] == [
        dict(valid_pairs=1, missing_pairs=0, delta="1000"),
        dict(valid_pairs=1, missing_pairs=1, delta="-20"),
        dict(valid_pairs=0, missing_pairs=1, delta="0"),
        dict(valid_pairs=1, missing_pairs=0, delta="0"),
    ]
    assert packet["evidence"] == evidence and "signals" not in packet
    assert packet["required_fields"] == ["receipt", "value", "signals", "finding"]
    assert "receipt, value, signals, finding" in args[0]["content"]
    assert "up/full" not in args[1]["content"] and "down/gap" not in args[1]["content"]
    for other in ("study", "memo"):
        text = tools.finding_messages(other, "", {}, "0", "test", "")[1]["content"]
        assert "rows_for_signals" not in tools.unpack(text)


@pytest.mark.parametrize("repeat", [False, True])
def test_t31_t38_missing_receipt_rejected_before_review_and_no_untrusted_replay(
    kernel, tmp_path, monkeypatch, repeat
):
    seen = []
    marker = "UNTRUSTED_FORMAT_RETRY"

    async def malformed(item):
        assert marker not in json.dumps(item)
        if item.get("method") != "compare":
            return
        seen.append(item)
        if repeat or len(seen) == 1:
            reply = json.dumps(dict(finding=marker, **offline_observations(item)))
            return httpx.Response(200, content=data(frames(reply, model="deepseek-flash")))

    k = kernel
    actor, calls, _ = fixture(k, tmp_path, monkeypatch, intercept=malformed)
    plan = propose(k, actor)
    approve(k, actor, plan)
    with loopback(k):
        runner.tick(k, True)
    delivery = read(k, actor, plan["intake_id"])["delivery"]
    assert len(seen) == 2 and seen[0]["receipt"] != seen[1]["receipt"]
    assert not seen[0]["feedback"] and seen[1]["feedback"] == tools.REPORT_RETRY
    assert delivery["tasks"][0]["feedback"] == tools.REPORT_RETRY
    assert delivery["tasks"][0]["rounds"] == 2 and not delivery["tasks"][0]["can_return"]
    assert delivery["calls"] == (4 if repeat else 6)
    assert len(calls) == delivery["calls"] + 2
    assert len(k.rows("reviews")) == (0 if repeat else 2)
    files = [artifact["data"] for artifact in k.rows("artifacts")]
    assert [f["mime"] for f in files if not f["run_id"]] == ["text/csv"]
    outputs = [f for f in files if f["run_id"]]
    assert len(outputs) == (0 if repeat else 2)
    first = k.rows("runs")[0]
    assert all(f["run_id"] != first["id"] for f in outputs)
    assert first["data"]["error_code"] == "INVALID_INPUT" and not first["data"]["result_refs"]
    assert k.rows("applications")[0]["meta"]["history"][0]["event"] == first["id"]
    assert delivery["state"] == ("blocked" if repeat else "submitted")
    assert not k.rows("missions")[0]["data"]["complete"]


@pytest.mark.parametrize(
    ("goal", "slower", "choice"),
    [
        ("balanced", 1200, 1),  # 20% slower, 75% less expensive
        ("speed", 1200, 0),
        ("economy", 1200, 1),
        ("balanced", 6000, 0),  # 6x slower is not worth the saving
        ("economy", 6000, 1),
    ],
)
def test_t34_t41_t43_solo_preferences_share_the_full_roster(
    kernel, tmp_path, monkeypatch, goal, slower, choice
):
    """Keep real constraints and quotes. Supply controlled duration and price forecasts."""
    from dataclasses import replace
    from closure import optimizer

    k = kernel
    owner, calls, people = fixture(k, tmp_path, monkeypatch)
    mode = optimizer.Mode

    def known_forecasts(*args, **kwargs):
        original = mode(*args, **kwargs)
        idx = people.index(original.worker)
        return replace(original, ms=(1000, slower)[idx], expected=(400, 100)[idx])

    monkeypatch.setattr(optimizer, "Mode", known_forecasts)
    draft = work(k, mode="solo", objective=goal, pool=people)
    proposed = propose(k, owner, draft)
    plan = proposed["review"]["work"]
    assert {a["identity_id"] for a in plan["assignments"]} == {people[choice]}
    assert plan["makespan_ms"] == 2 * (1000, slower)[choice]
    assert sum(a["estimated_micro"] for a in plan["assignments"]) == 2 * (400, 100)[choice]
    assert plan["calls"] == 8 and plan["micro"] == 40000
    assert len(calls) == 2 and not k.rows("runs") and not k.rows("teams")
    assert plan["optimal"] and 0 < plan["explored"] <= 2000
