"""T30. Owner review, atomic application, fault boundaries and the existing local Worker."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from threading import Barrier, Thread
import json
import socket
import time

import pytest
import uvicorn

from closure import proposals, runner, knowledge
from closure.api import create_app
from closure.core import DomainError, GLOBAL, uid
from tests.test_api import pair, write
from tests.test_m4_intakes import create, draft, submit, read, managed, counts, submit_body, file
from tests.test_m4_planning import binding


def build(k, document=None):
    a = managed(k)
    i = create(k, a, document)
    submit(k, a, i)
    return a, read(k, a, i)


def approve(k, a, row, **kw):
    return k.command("proposal.approve_apply", binding(row), row["review"]["version"], a, **kw)


def snapshot(k):
    return dict(
        counts=counts(k),
        files=sorted(p.name for p in k.settings.files.iterdir()),
        events=len(k.events()),
        resources={
            name: len(k.rows(name))
            for name in ("applications", "identities", "agent_specs", "grants", "capabilities")
        },
    )


def test_t30_exact_version_preview_double_click_and_ack_loss(kernel, record_property):
    k = kernel
    a, row = build(k)
    before = snapshot(k)
    assert approve(k, a, row, preview=True)["valid"] and snapshot(k) == before
    key = uid()
    result = approve(k, a, row, key=key)
    after = snapshot(k)
    assert approve(k, a, row, key=key) == result and snapshot(k) == after
    with pytest.raises(DomainError) as e:
        approve(k, a, row)
    assert e.value.code == "STALE_VERSION"
    receipt = k.row("applications", result["resource"]["id"])["data"]
    assert receipt["digest"] == row["review"]["data"]["digest"]
    assert receipt["graph_revision"] == 1 and receipt["project_id"] == result["id_map"]["first_project"]
    assert k.row("participations", receipt["agent_id"])["data"]["identity_id"] == receipt["identity_id"]
    assert k.row("budgets", receipt["budget_id"])["data"]["limit_amount"] == 4
    assert set(k.row("graphs", receipt["project_id"])["data"]["nodes"]) == set(receipt["task_ids"])
    assert read(k, a, row["intake_id"])["data"]["state"] == "applied"
    assert len(k.rows("projects")) == len(k.rows("missions")) == len(k.rows("applications")) == 1
    assert (
        not k.rows("approvals") and not k.rows("effects") and not k.rows("turns") and not k.rows("runs")
    )
    seq = [e for e in k.events() if e["trace_id"] == receipt["trace_id"]]
    assert seq[-1]["type"] == "application.changed" and seq[-1]["seq"] == result["cursor"]
    assert any(e["type"] == "project.changed" for e in seq)
    assert not k.rows("workers")[0]["meta"].get("bound")
    record_property(
        "commission",
        dict(
            before=before,
            after=after,
            proposal=binding(row),
            version=row["review"]["version"],
            key=key,
            receipt=receipt,
            cursor=result["cursor"],
            events=[(e["seq"], e["type"]) for e in seq],
        ),
    )
    assert all(
        "tool.invoke" not in g["data"]["actions"] and "model.invoke" not in g["data"]["actions"]
        for g in k.rows("grants")
    )


@pytest.mark.parametrize(
    "point",
    [
        "before_first_project",
        "before_commission_graph",
        "after_commission_graph",
        "commission_receipt",
        "before_guard",
        "publish",
    ],
)
def test_t30_build_fault_does_not_publish_or_dispatch(kernel, point, monkeypatch, record_property):
    k = kernel
    a, row = build(k)
    before = snapshot(k)
    key = uid()

    def interrupt(*args):
        raise RuntimeError("interrupted")

    if point == "publish":
        monkeypatch.setattr(knowledge, "stage_file", interrupt)
    else:
        k.settings.hooks[point] = interrupt
    with pytest.raises(RuntimeError, match="interrupted"):
        approve(k, a, row, key=key)
    k.settings.hooks.clear()
    monkeypatch.undo()
    after = snapshot(k)
    assert after == before and read(k, a, row["intake_id"]) == row
    approve(k, a, row, key=key)
    record_property(
        "commission", dict(point=point, key=key, before=before, after=after, retried=snapshot(k))
    )
    assert len(k.rows("applications")) == len(k.rows("projects")) == 1
    assert not k.rows("runs")


@pytest.mark.parametrize("race", ["save", "double", "lost"])
def test_t30_approve_and_revise_race_only_one_commit(kernel, race, record_property):
    k = kernel
    a, q = build(k)
    rendezvous = Barrier(2)
    command_id = uid()

    def act(action):
        rendezvous.wait(10)
        try:
            if action == "save":
                v2 = q["draft"] | dict(project_name="另一版")
                return k.command("proposal.submit", submit_body(q, v2), q["version"], a)
            return approve(k, a, q, key=command_id if action != "double" else uid())
        except DomainError as e:
            return e.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(act, ["first", race]))
    winners = [r for r in replies if isinstance(r, dict)]
    assert len(winners) == (2 if race == "lost" else 1)
    if race == "lost":
        assert winners[0] == winners[1]
    else:
        assert "STALE_VERSION" in replies
    applied = int(winners[0]["resource"]["kind"] == "application")
    assert len(k.rows("applications")) == len(k.rows("projects")) == applied
    assert len(k.rows("tasks")) == 2 * applied and len(k.rows("proposals")) == 2 - applied
    assert not k.rows("runs") and not k.rows("approvals")
    record_property(
        "commission",
        dict(
            race=race,
            key=command_id,
            proposal=binding(q),
            applied=applied,
            successes=len(winners),
            denials=[r for r in replies if isinstance(r, str)],
            after=snapshot(k),
        ),
    )


@pytest.mark.parametrize(
    "case", ["budget", "permission", "identity", "space", "pause", "digest", "expired", "manual_expiry"]
)
def test_t30_drift_expiry_and_no_partial_project(kernel, case, record_property):
    k = kernel
    a = managed(k)
    person = k.command(
        "identity.create", dict(name="原接收人", role="本地执行", coordinator=False), actor=a
    )["resource"]["id"]
    sid = k.command("space.create", dict(name="保留空间"), actor=a)["resource"]["id"]
    k.command("space.contact", dict(space_id=sid, identity_id=person), 1, a)
    i = create(k, a, draft(space_id=sid, identity_id=person, receiver="space"))
    submit(k, a, i)
    q = read(k, a, i)
    if case == "budget":
        k.command(
            "budget.configure",
            dict(
                account_id=None,
                unit="calls",
                mode="simulated",
                limit_amount=2,
                scope=dict(kind="global", id=GLOBAL),
                parent_id=None,
            ),
            actor=a,
        )
    elif case == "permission":
        k.command(
            "capability.configure",
            dict(
                alias="blocked",
                kind="runtime",
                config_ref="deterministic.csv",
                enabled=False,
                capability_id=None,
                mode="simulated",
            ),
            actor=a,
        )
    elif case == "identity":
        k.command(
            "identity.revise",
            dict(identity_id=person, name="已改名", role="新职责", coordinator=False),
            1,
            a,
        )
    elif case == "space":
        k.command("space.contact", dict(space_id=sid, identity_id=None), 2, a)
    elif case == "pause":
        k.command("system.pause", dict(paused=True, reason="test"), 1, a)
        k.command("system.pause", dict(paused=False, reason="test"), 2, a)
    elif case == "digest":
        q["review"]["data"]["digest"] = "f" * 64
    elif case == "expired":
        then = k.atomic(lambda tx: tx.now) + timedelta(days=2)
        k.settings.clock = lambda: then
        k.atomic(proposals.expire_due)
        a = managed(k)
    else:
        k.command("proposal.expire", binding(q), 1, a)
    before = snapshot(k)
    with pytest.raises(DomainError) as denied:
        approve(k, a, q)
    assert denied.value.code in ("STALE_VERSION", "APPROVAL_STALE", "BUDGET_EXCEEDED", "SCOPE_DENIED")
    assert snapshot(k) == before and not k.rows("applications") and not k.rows("projects")
    record_property(
        "commission", dict(change=case, before=before, after=snapshot(k), denial=denied.value.code)
    )
    if case in ("expired", "manual_expiry"):
        assert read(k, a, i)["review"]["data"]["state"] == "expired"


def test_t30_owner_http_response_lost_then_retry_same_key(kernel):
    k = kernel
    _, row = build(k)
    with pair(k) as c:
        c.headers["X-CSRF-Token"] = c.get("session/csrf").json()["csrf_token"]
        key = uid()

        def click():
            return write(c, "proposal.approve_apply", binding(row), 1, key=key)

        assert click().status_code == 200
        again = click()
        assert (
            again.status_code == 200 and again.json()["resource"]["id"] == k.rows("applications")[0]["id"]
        )
        assert len(k.rows("workers")) == 1 and not k.rows("runs")


@contextmanager
def loopback(k):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        k.settings.origin = "http://127.0.0.1:" + str(sock.getsockname()[1])
        server = uvicorn.Server(
            uvicorn.Config(create_app(k), log_level="error", access_log=False, ws="none")
        )
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(300):
                if server.started:
                    break
                time.sleep(0.02)
            assert server.started
            yield
        finally:
            server.should_exit = True
            thread.join(10)
            assert not thread.is_alive()


@pytest.mark.parametrize("operation", ["stats", "text_stats", "checklist"])
def test_t30_manual_no_api_executes_via_local_worker_and_verifier(
    kernel, tmp_path, monkeypatch, operation, record_property
):
    k = kernel
    monkeypatch.setenv("CLOSURE_HOME", str(tmp_path / "home"))
    d = draft()
    if operation != "stats":
        d.update(
            material=file("中文\ntext\n"),
            tasks=[
                dict(
                    key="A",
                    method=operation,
                    objective="统计文本" if operation == "text_stats" else "人工核对",
                    assignee_id=None,
                    depends_on=[],
                    covers=["C1"],
                )
            ],
            criteria=[dict(key="C1", text="文本计数正确" if operation == "text_stats" else "核对记录")],
        )
    a, q = build(k, d)
    approve(k, a, q)
    assert not k.rows("runs") and not k.settings.models and not k.settings.chat
    with loopback(k):
        runner.tick(k, True)
        runner.tick(k, True)
    assert len(k.rows("runs")) == len(d["tasks"])
    assert not k.rows("turns") and not k.rows("_m2_calls")
    assert not k.rows("effects") and not k.rows("approvals")
    assert k.rows("missions")[0]["data"]["complete"] == (operation != "checklist")
    record_property(
        "commission",
        dict(
            operation=operation,
            receipt=k.rows("applications")[0]["data"],
            outcomes={
                kind: [dict(id=r["id"], data=r["data"]) for r in k.rows(kind)]
                for kind in ("runs", "reviews", "tasks", "budgets", "artifacts")
            },
        ),
    )
    tasks = k.rows("tasks")
    outputs = [
        knowledge.read_file(k.settings.files, x["data"]["sha256"])
        for x in k.rows("artifacts")
        if x["data"]["run_id"]
    ]
    if operation == "stats":
        assert all(t["data"]["state"] == "succeeded" for t in tasks)
        assert json.loads(outputs[0]) == dict(n=3, sum=12, mean=4.0)
        assert outputs[1] == b"n=3, sum=12, mean=4.0\n"
    elif operation == "text_stats":
        assert json.loads(outputs[0]) == dict(lines=2, characters=8, sha256=d["material"]["sha256"])
    else:
        assert "尚未完成" in outputs[0].decode()
        assert any(x["data"]["reviewer_kind"] == "human" for x in k.rows("reviews"))
    assert all(
        b["data"]["settled"] == len(tasks) and b["data"]["reserved"] == 0 for b in k.rows("budgets")
    )


@pytest.mark.parametrize("stage", ["private_write", "before_commit"])
def test_t30_commission_binding_recovers_without_two_dispatches(kernel, tmp_path, monkeypatch, stage):
    k = kernel
    home = tmp_path / "home"
    monkeypatch.setenv("CLOSURE_HOME", str(home))
    a, q = build(k)
    approve(k, a, q)
    worker = k.rows("workers")[0]
    path = home / ("worker-" + worker["id"])

    def fault(*args):
        raise OSError("simulated worker storage failure")

    with monkeypatch.context() as mp:
        if stage == "private_write":
            mp.setattr(runner, "private_write", fault)
        else:
            mp.setitem(k.settings.hooks, "before_commit", fault)
        with pytest.raises(OSError, match="storage failure"):
            runner.bind_commission_workers(k)
    assert not k.rows("workers")[0]["meta"].get("bound") and not k.rows("runs")
    assert path.exists() == (stage == "before_commit")
    if path.exists():
        with pytest.raises(DomainError) as exc:
            k.authenticate(path.read_text())
        assert exc.value.code == "INVALID_CREDENTIAL"
    with loopback(k):
        runner.tick(k, True)
        runner.tick(k, True)
    assert path.stat().st_mode & 0o077 == 0 and k.authenticate(path.read_text())["role"] == "W"
    assert len(k.rows("runs")) == 2 and len(k.rows("applications")) == 1
    assert not k.rows("effects") and not k.rows("turns")
    assert k.rows("missions")[0]["data"]["complete"]


def test_t30_commission_cannot_be_bootstrapped_as_gateway(kernel):
    k = kernel
    a, q = build(k)
    approve(k, a, q)
    with pytest.raises(DomainError) as exc:
        k.bootstrap(k.rows("workers")[0]["id"], gateway=True)
    assert exc.value.code == "SCOPE_DENIED"
    assert not k.rows("workers")[0]["meta"].get("bound") and not k.rows("runs")


@pytest.mark.parametrize("mode", ["coordinator", "agent", "space"])
def test_t30_approve_revised_model_plan_and_restore_chain(kernel, tmp_path, monkeypatch, mode):
    from closure import backup
    from closure.db import migrate
    from closure.kernel import Kernel, Settings
    from tests.test_m4_upgrade import empty
    from tests.test_m4_planning import setup, request, perform, REVISED, COMMENT

    k = kernel
    monkeypatch.setenv("CLOSURE_HOME", str(tmp_path / "home"))
    a, c, calls, i = setup(k, tmp_path, mode, clarified=True)
    assert perform(k, request(k, a, i, c))["state"] == "completed"
    q = read(k, a, i)
    returned = dict(binding(q), draft=q["draft"] | dict(project_name=REVISED), comment=COMMENT)
    k.command("proposal.return", returned, q["review"]["version"], a)
    assert perform(k, request(k, a, i, c))["state"] == "completed"
    latest = read(k, a, i)
    assert latest["review"]["data"]["number"] == 2
    assert len(calls) == 3 and not k.rows("projects")
    assert approve(k, a, latest, preview=True)["valid"] and not k.rows("runs")
    key = uid()
    receipt = approve(k, a, latest, key=key)
    app = k.rows("applications")[0]["data"]
    assert app["number"] == 2 and app["proposal_id"] == latest["review"]["id"]
    assert app["intake_id"] == i and app["identity_id"] == latest["draft"]["identity_id"]
    assert app["project_id"] == k.rows("projects")[0]["id"]
    assert len(k.rows("spaces")) == 1 and len(k.rows("identities")) == 2
    with loopback(k):
        runner.tick(k, True)
    assert len(calls) == 3 and len(k.rows("runs")) == 2 and k.rows("missions")[0]["data"]["complete"]
    assert not k.rows("approvals") and not k.rows("effects")
    assert approve(k, a, latest, key=key) == receipt
    k.command("system.pause", dict(paused=True, reason="checkpoint"), actor=a)
    folder = backup.save(k, a, tmp_path / "saved", recovery=True)
    assert not any(b"private-fixture" in p.read_bytes() for p in folder.rglob("*") if p.is_file())
    with empty() as (new, _):
        migrate(new)
        backup.restore(
            folder, new, tmp_path / "copy", manifest_sha256=backup.sha(folder / "manifest.json")
        )
        copy = Kernel(new, Settings(tmp_path / "copy", tmp_path / "inbox", m4=True))
        for kind in (
            "intakes",
            "proposals",
            "applications",
            "turns",
            "_m2_calls",
            "model_accounts",
            "reviews",
            "artifacts",
        ):
            assert {r["id"]: r["data"] for r in copy.rows(kind)} == {
                r["id"]: r["data"] for r in k.rows(kind)
            }
        assert copy.settings.models is None and copy.settings.chat is None
        assert copy.rows("system")[0]["data"]["paused"]
        runner.bind_commission_workers(copy)
        assert not any(r["meta"].get("bound") for r in copy.rows("workers"))
        assert copy.rows("system")[0]["meta"]["recovery_id"]
        old_token = (tmp_path / "home" / ("worker-" + app["worker_id"])).read_text()
        with pytest.raises(DomainError) as denied:
            copy.authenticate(old_token)
        assert denied.value.code == "INVALID_CREDENTIAL"
        with new.connect() as db:
            assert db.exec_driver_sql("SELECT count(*) FROM tokens").scalar_one() == 0


@pytest.mark.parametrize("report", [b"n=3, mean=4.0\n", b"n=3, sum=13, mean=4.0\n"])
def test_t30_commission_report_missing_or_wrong_sum_fails_review(kernel, tmp_path, monkeypatch, report):
    monkeypatch.setenv("CLOSURE_HOME", str(tmp_path / "home"))
    a, q = build(kernel)
    approve(kernel, a, q)
    author = runner.author

    def incomplete(*args, **kwargs):
        mime, body = author(*args, **kwargs)
        return (mime, report) if mime == "text/plain" else (mime, body)

    monkeypatch.setattr(runner, "author", incomplete)
    with loopback(kernel):
        runner.tick(kernel, True)
        runner.tick(kernel, True)
    assert sorted(t["data"]["state"] for t in kernel.rows("tasks")) == ["failed", "succeeded"]
    assert not kernel.rows("missions")[0]["data"]["complete"]
    assert any(r["data"]["status"] == "fail" for r in kernel.rows("reviews"))
    assert len(kernel.rows("runs")) == 2 and not kernel.rows("turns")


@pytest.mark.parametrize("separator", ["\n", "\r\n", "\r"])
def test_t30_approved_csv_line_endings_and_half_even_report(separator):
    from hashlib import sha256

    from closure import verification

    source = file(separator.join(["x", "1", "1", "2", "5", ""]))
    proof = dict(id="sample", kind="artifact", sha256=source["sha256"])
    mime, calculation = runner.author(
        {"criteria": ["计算正确"], "required_inputs": [proof]},
        {"input_evidence": [proof]},
        lambda _: source["text"].encode(),
    )
    assert mime == "application/json"
    assert json.loads(calculation) == {"n": 4, "sum": 9, "mean": 2.2}
    assert verification.check_calculation(source["text"].encode(), calculation)

    result = dict(id="validated", kind="artifact", sha256=sha256(calculation).hexdigest())
    for criterion, expected in (
        ("报告可追溯", b"n=4, mean=2.2\n"),
        (verification.DETAILED_REPORT, b"n=4, sum=9, mean=2.2\n"),
    ):
        detailed = criterion == verification.DETAILED_REPORT
        mime, report = runner.author(
            {"criteria": [criterion]}, {"input_evidence": [result]}, lambda _: calculation
        )
        assert mime == "text/plain" and report == expected
        assert verification.check_report(calculation, report, include_sum=detailed)
        assert not verification.check_report(calculation, report, include_sum=not detailed)
