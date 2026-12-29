"""T45. A human sign-off, software version, description and call grant are distinct."""

from base64 import b64encode

import pytest

from closure import knowledge, recipes, runner
from closure.core import DomainError
from tests.support import world
from tests.test_domain_transactions import other_world
from tests.test_m4_conversation_projects import target, review
from tests.test_m4_dialogue import start
from tests.test_m4_identity import identity, bind
from tests.test_teamwork import EXAMPLE, approve, decide, fixture, loopback, read, work


def delivered(k, tmp_path, monkeypatch):
    owner, calls, (person, _) = fixture(k, tmp_path, monkeypatch)
    a = world(k)
    b = other_world(k, a)
    seat = bind(k, person, a)
    bind(k, person, b)
    thread = start(k, owner, identity(k, "CEO", True))
    doc = work(k, retries=0, pool=[person])
    doc.update(
        space_id=k.row("missions", a.mission)["data"]["space_id"],
        space_name="",
        project_name=k.row("projects", a.project)["data"]["name"],
        target=target(k, a.project),
    )
    q = review(k, owner, thread, doc)
    aid = approve(k, owner, q)["resource"]["id"]
    with loopback(k):
        runner.tick(k, True)
    record = read(k, owner, q["intake_id"])["delivery"]
    assert record["state"] == "submitted"
    tid = k.row("applications", aid)["data"]["task_ids"][0]
    source = k.row("tasks", tid)["data"]["required_inputs"][0]["id"]
    columns = doc["orchestration"]["columns"]

    return owner, calls, person, a, b, seat, record, tid, source, columns


def test_t45_signed_recipe_isolation_and_reversible_upgrade(kernel, tmp_path, monkeypatch):
    k = kernel
    owner, calls, person, a, b, seat, record, tid, source, columns = delivered(k, tmp_path, monkeypatch)

    def propose(previous=None, cols=columns, description="先按编号去重，再核对单位"):
        body = dict(
            task_id=tid, previous_id=previous, name="分组对照", description=description, columns=cols
        )
        return k.command("recipe.propose", body, k.row("tasks", tid)["version"], owner)["resource"]["id"]

    def check(i):
        k.command("recipe.check", dict(recipe_id=i), 1, owner)
        return k.row("recipes", i)["data"]

    def permit(w, i, permission, expected=None):
        p = dict(recipe_id=i, project_id=w.project, identity_id=person, permission=permission)
        return k.command("recipe.license", p, expected, owner)["resource"]["id"]

    def invoke(i, source_id=source, expected=1):
        return k.command("recipe.invoke", dict(license_id=i, source_id=source_id), expected, owner)

    with pytest.raises(DomainError):
        propose()
    assert not k.rows("recipes") and not k.rows("knowledge")
    decide(k, owner, record)
    r1 = propose()
    with pytest.raises(DomainError):
        permit(a, r1, "execute")
    assert check(r1)["state"] == "active"
    la = permit(a, r1, "execute")
    lb = permit(b, r1, "read")
    raw = k.atomic(
        lambda tx: knowledge.upload(
            tx,
            dict(
                project_id=b.project,
                mime="text/csv",
                source="local.csv",
                data_base64=b64encode(EXAMPLE.encode()).decode(),
            ),
        ),
        k.owner,
    )
    for args in [(lb, raw["id"]), (la, raw["id"])]:
        with pytest.raises(DomainError) as denied:
            invoke(*args)
        assert denied.value.code == "SCOPE_DENIED"
    assert not k.rows("invocations")
    receipt = invoke(la)
    original = k.row("invocations", receipt["resource"]["id"])
    assert "1030" in original["data"]["summary"]
    bad = propose(r1, columns[:-1] + ["malformed-field"])
    assert check(bad)["state"] == "failed"
    assert k.row("recipes", r1)["data"]["state"] == "active"
    invoke(la)
    good = propose(r1, description="新说明。仅对同一量纲计算差额。")
    assert check(good)["state"] == "active" and k.row("recipes", r1)["data"]["state"] == "superseded"
    with pytest.raises(DomainError):
        invoke(la)
    assert k.row("invocations", original["id"]) == original
    assert original["data"]["sha256"] == k.row("recipes", r1)["data"]["sha256"]
    assert all(r["data"]["recipe_id"] == r1 for r in k.rows("invocations"))
    k.command("recipe.rollback", dict(recipe_id=good), 2, owner)
    assert k.row("recipes", r1)["data"]["state"] == "active"
    invoke(la)
    permit(a, r1, "revoked", 1)
    with pytest.raises(DomainError):
        invoke(la, expected=2)
    permit(a, r1, "execute", 2)
    k.command("participation.revoke", dict(participation_id=seat), 1, owner)
    with pytest.raises(DomainError):
        invoke(la, expected=3)
    assert k.row("licenses", la)["data"]["permission"] == "revoked"
    assert k.row("licenses", lb)["data"]["permission"] == "read"
    with pytest.raises(DomainError):
        invoke(la, expected=4)
    assert len(calls) == 6 and not k.rows("knowledge") and not k.rows("facets")


def test_t45_worker_rejects_unknown_columns_and_disagreed_evidence(monkeypatch):
    fields = EXAMPLE.splitlines()[0].split(",")
    with pytest.raises(DomainError) as bad_columns:
        recipes.run_tool(EXAMPLE, ["anything"] * 5)
    assert bad_columns.value.code == "EVIDENCE_MISMATCH"
    monkeypatch.setattr(recipes.crosscheck, "difference", lambda *args: {})
    with pytest.raises(DomainError) as divergent:
        recipes.run_tool(EXAMPLE, fields)
    assert divergent.value.code == "EVIDENCE_MISMATCH"
