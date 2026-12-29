"""T44. No chat search, no accidental expansion of project or task rights."""

from datetime import timedelta

import pytest

from closure import facets, goals, knowledge, runner
from closure.core import DomainError, stamp, uid
from tests.support import world
from tests.test_domain_transactions import accepted, other_world, pending
from tests.test_m4_conversation_projects import review, target
from tests.test_m4_dialogue import start
from tests.test_m4_identity import bind, identity
from tests.test_teamwork import approve, decide, fixture, loopback, read, work


def index(k, version, **extra):
    p = (
        dict(
            version_id=version["id"],
            scope="project",
            category="fact",
            identity_id=None,
            context="窗口一 / 原始样本",
        )
        | extra
    )
    return k.command("facet.index", p, version["version"])["resource"]["id"]


def grant(k, fid, w, person, purpose="验算", seconds=600):
    expires = k.atomic(lambda tx: stamp(tx.now + timedelta(seconds=seconds)))
    p = dict(facet_id=fid, project_id=w.project, identity_id=person, purpose=purpose, expires_at=expires)
    return k.command("disclosure.grant", p, 1)["resource"]["id"]


def retrieve(k, w, person, **params):
    body = (
        dict(project_id=w.project, identity_id=person, purpose="验算", query="*", limit_bytes=1024)
        | params
    )
    receipt = k.command("retrieval.freeze", body)
    return k.row("retrievals", receipt["resource"]["id"])


def test_t44_filter_before_search_and_pin_each_grant(kernel, tmp_path, monkeypatch):
    k = kernel
    owner, calls, (who, other) = fixture(k, tmp_path, monkeypatch)
    a = world(k)
    b = other_world(k, a)
    bind(k, who, a)
    bind(k, who, b)
    private = "LOCAL-" + uid()
    thread = start(k, owner, other)
    k.command("conversation.draft", thread | dict(text=private, attachment=None), 1, owner)
    _, denied = pending(k, a.project, "v1")
    with pytest.raises(DomainError):
        index(k, denied)
    _, v = accepted(k, a.project)
    facet = index(k, v, scope="identity", identity_id=who, category="counterexample")
    _, v2 = accepted(k, a.project)
    second = index(k, v2, scope="space", category="hypothesis")
    assert len(retrieve(k, a, who)["data"]["hits"]) == 2
    blank = retrieve(k, b, who)
    assert not blank["data"]["hits"] and not blank["data"]["excluded"]
    assert not blank["data"]["omitted"] and facet not in str(blank) and second not in str(blank)
    share = grant(k, facet, b, who)
    with pytest.raises(DomainError):
        grant(k, facet, b, other)
    assert not retrieve(k, b, who, purpose="其他")["data"]["hits"]
    small = retrieve(k, b, who, limit_bytes=1)
    assert small["data"]["omitted"] == [dict(facet_id=facet, reason="size")]
    result = retrieve(k, b, who, query="窗口")
    text = k.atomic(lambda tx: facets.read(tx, result))
    assert "counterexample" in text and "hypothesis" not in text
    assert result["data"]["used_bytes"] == len(text.encode())
    assert private not in str(result) + text + str(k.rows("blackboard")) and len(calls) == 2
    assert result["data"]["hits"][0]["disclosure_id"] == share
    assert len(result["data"]["sha256"]) == 64
    # A targeted grant does not create any legacy whole-project binding.
    with pytest.raises(DomainError):
        k.atomic(lambda tx: knowledge.binding(tx, b.project, v, agent_id=b.agent))
    k.command("disclosure.revoke", dict(disclosure_id=share), 1)
    new = grant(k, facet, b, who)
    assert new != share and not k.atomic(lambda tx: facets.current(tx, result))
    assert retrieve(k, b, who)["data"]["hits"][0]["disclosure_id"] == new


@pytest.mark.parametrize("event", ["correction", "revoke", "expiry"])
def test_t44_only_the_readers_are_invalidated(kernel, tmp_path, monkeypatch, event):
    k = kernel
    owner, calls, (person, _) = fixture(k, tmp_path, monkeypatch)
    a = world(k)
    b = other_world(k, a)
    bind(k, person, b)
    item, v = accepted(k, a.project)
    f = index(k, v)
    share = grant(k, f, b, person)
    r = retrieve(k, b, person)
    doc = work(k, retries=0, retrieval_id=r["id"], pool=[person])
    doc["tasks"][0].update(objective="验算", assignee_id=person)
    doc["tasks"] = doc["tasks"][:1]
    doc["criteria"] = doc["criteria"][:1]
    doc.update(
        space_id=k.row("missions", a.mission)["data"]["space_id"],
        space_name="",
        project_name=k.row("projects", b.project)["data"]["name"],
        target=target(k, b.project),
    )
    thread = start(k, owner, identity(k, "CEO", True))
    q = review(k, owner, thread, doc)
    aid = approve(k, owner, q)["resource"]["id"]
    # A parallel, unrelated application in another project is a negative control.
    from tests.test_teamwork import propose

    q2 = propose(k, owner, work(k, retries=0))
    bid = approve(k, owner, q2)["resource"]["id"]
    with loopback(k):
        runner.tick(k, True)
    records = [read(k, owner, x["intake_id"])["delivery"] for x in (q, q2)]
    assert all(r["state"] == "submitted" for r in records)
    for x in records:
        decide(k, owner, x)
    affected = k.row("applications", aid)["data"]["task_ids"][0]
    unaffected = k.row("applications", bid)["data"]["task_ids"][0]
    assert k.atomic(lambda tx: goals.current_proof(tx, tx.get("tasks", affected)))
    assert len([s for s in k.rows("snapshots") if s["meta"].get("retrieval_id") == r["id"]]) == 1
    if event == "revoke":
        k.command("disclosure.revoke", dict(disclosure_id=share), 1)
    elif event == "correction":
        accepted(k, a.project, "v2", item)
    else:
        after = k.atomic(lambda tx: tx.now + timedelta(seconds=601))
        k.settings.clock = lambda: after
        k.atomic(lambda tx: goals.refresh(tx, b.project))
    assert not k.atomic(lambda tx: facets.current(tx, r))
    assert k.row("tasks", affected)["data"]["stale"]
    assert k.atomic(lambda tx: goals.current_proof(tx, tx.get("tasks", unaffected)))
    assert not retrieve(k, b, person)["data"]["hits"]
