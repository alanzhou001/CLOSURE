"""T28. A credential-free workbench can draft and review a plan, with no runtime writes."""

from copy import deepcopy
from datetime import timedelta

import pytest

from closure.contract import check
from closure.core import DomainError, fingerprint, stamp, uid
from closure.intakes import detail
from tests.test_api import pair, write

SPACE = "研究"
GOAL = "按 x 列计算均值并生成可复核的短报告。"
FILE = "x\n1\n2\n9\n"


def file(text=FILE):
    return dict(name="sample.csv", text=text, sha256=fingerprint(text))


def draft(**changes):
    def task(key, method, dep, criterion):
        return dict(
            key=key,
            objective="计算均值" if not dep else "核对报告",
            method=method,
            assignee_id=None,
            depends_on=dep,
            covers=[criterion],
        )

    return (
        dict(
            goal=GOAL,
            space_id=None,
            space_name=SPACE,
            project_name="单列统计",
            receiver="manual",
            identity_id=None,
            material=file(),
            reference=None,
            valid_until=None,
            limit=4,
            clarification="",
            criteria=[dict(key="C1", text="计算正确"), dict(key="C2", text="报告可追溯")],
            tasks=[task("A", "stats", [], "C1"), task("B", "report", ["A"], "C2")],
        )
        | changes
    )


def managed(k):
    k.settings.m4 = True
    return k.authenticate(k.pair(k.pairing()))


def create(k, a, d=None, source=None):
    return k.command("intake.open", dict(draft=d or draft(), source=source), actor=a)["resource"]["id"]


def read(k, a, ident, proposal_id=None):
    return check("IntakeDetail", k.atomic(lambda tx: detail(tx, ident, proposal_id), a))


def submit_body(q, d=None):
    prev = q["review"]
    return dict(
        intake_id=q["intake_id"],
        draft=d or q["draft"],
        prior_id=prev and prev["id"],
        prior_digest=prev and prev["data"]["digest"],
    )


def submit(k, a, i, d=None, **kw):
    q = read(k, a, i)
    return k.command("proposal.submit", submit_body(q, d), q["version"], a, **kw)


def counts(k):
    return {
        kind: len(k.rows(kind))
        for kind in (
            "spaces",
            "projects",
            "agents",
            "participations",
            "missions",
            "tasks",
            "graphs",
            "runs",
            "approvals",
            "effects",
            "budgets",
            "reservations",
            "artifacts",
            "workers",
            "_m2_calls",
            "turns",
        )
    }


def test_t28_incomplete_roundtrip_edits_and_review_without_credentials(kernel, record_property):
    k = kernel
    a = managed(k)
    before = counts(k)
    assert not any(before.values()) and not k.settings.models and not k.settings.chat
    initial = draft(goal="先留一份", material=None, criteria=[], tasks=[])
    i = create(k, a, initial)
    event = k.events()[-1]
    assert initial["goal"] not in str(event)
    k.revoke_session(a["session_id"])
    b = managed(k)
    q = read(k, b, i)
    assert q["draft"] == q["initial"] == initial and q["version"] == 1
    p = dict(intake_id=i, draft=draft())
    pre = k.command("intake.save", p, 1, b, preview=True)
    assert pre["valid"] and read(k, b, i) == q and counts(k) == before
    k.command("intake.save", p, 1, b)
    with pytest.raises(DomainError) as stale:
        k.command("intake.save", p, 1, b)
    assert stale.value.code == "STALE_VERSION"
    q = read(k, b, i)
    assert q["version"] == 2 and q["draft"] == draft() and "/goal" in q["history"][-1]["diff"]
    events = k.events()
    assert submit(k, b, i, preview=True)["valid"] and k.events() == events and not k.rows("proposals")
    key = uid()
    res = submit(k, b, i, key=key)
    assert k.command("proposal.submit", submit_body(q), 2, b, key) == res
    q = read(k, b, i)
    assert q["review"]["data"]["state"] == "pending" and q["data"]["state"] == "review"
    assert q["review"]["draft"] == draft() and len(q["review"]["data"]["digest"]) == 64
    assert q["initial"] == initial and counts(k) == before and len(k.rows("proposals")) == 1
    record_property(
        "commission",
        dict(
            before=before,
            after=counts(k),
            intake=i,
            proposal=q["review"]["id"],
            history=q["history"],
            proposal_digest=q["review"]["data"]["digest"],
            writes=3,
            previews=2,
        ),
    )


@pytest.mark.parametrize(
    "case,path,code",
    [
        ("empty", "/criteria/0/text", "INVALID_INPUT"),
        ("none", "/criteria", "INVALID_INPUT"),
        ("cycle", "/tasks/1/depends_on/0", "GRAPH_CYCLE"),
        ("missing", "/tasks/1/depends_on/0", "INVALID_INPUT"),
        ("orphan", "/criteria/1/key", "INVALID_INPUT"),
        ("island", "/tasks/1/covers", "INVALID_INPUT"),
        ("identity", "/tasks/1/assignee_id", "SCOPE_DENIED"),
        ("tool", "/tasks/0/method", "SCOPE_DENIED"),
        ("space", "/space_id", "SCOPE_DENIED"),
        ("reference", "/reference", "SCOPE_DENIED"),
        ("file", "/material", "EVIDENCE_MISMATCH"),
        ("expired", "/valid_until", "SNAPSHOT_STALE"),
        ("budget", "/limit", "BUDGET_EXCEEDED"),
        ("malformed", "/material", "INVALID_INPUT"),
    ],
)
def test_t28_invalid_plan_points_to_exact_field_and_nothing_is_dispatched(kernel, case, path, code):
    k = kernel
    a = managed(k)
    i = create(k, a)
    q = read(k, a, i)
    d = deepcopy(q["draft"])
    if case == "empty":
        d["criteria"][0]["text"] = " "
    elif case == "none":
        d["criteria"] = []
    elif case == "cycle":
        d["tasks"][0]["depends_on"] = ["B"]
    elif case == "missing":
        d["tasks"][1]["depends_on"] = ["Z"]
    elif case == "orphan":
        d["tasks"][1]["covers"] = []
    elif case == "island":
        d["tasks"][1]["covers"] = []
        d["criteria"].pop()
    elif case == "identity":
        d["tasks"][1]["assignee_id"] = uid()
    elif case == "tool":
        d["tasks"][0]["method"] = "external"
    elif case == "space":
        d["space_id"] = uid()
    elif case == "reference":
        d.update(
            material=None, reference=dict(item_id=uid(), version_id=uid(), version=1, sha256="a" * 64)
        )
    elif case == "file":
        d["material"]["text"] = "Changed"
    elif case == "expired":
        d["valid_until"] = stamp(k.atomic(lambda tx: tx.now) - timedelta(seconds=1))
    elif case == "budget":
        d["limit"] = 1
    elif case == "malformed":
        d["material"] = file("x\nx\n")
    events = k.events()
    for preview in (True, False):
        with pytest.raises(DomainError) as denied:
            submit(k, a, i, d, preview=preview)
        assert denied.value.code == code and denied.value.issues[0]["pointer"] == "/payload/draft" + path
    assert (
        read(k, a, i) == q
        and k.events() == events
        and not k.rows("proposals")
        and not any(counts(k).values())
    )


def test_t28_owner_http_read_history_and_failure_pointer(kernel):
    k = kernel
    k.settings.m4 = True
    with pair(k) as c:
        c.headers["X-CSRF-Token"] = c.get("session/csrf").json()["csrf_token"]
        r = write(c, "intake.open", dict(draft=draft(), source=None))
        assert r.status_code == 200
        i = r.json()["resource"]["id"]
        q = c.get("intakes/" + i).json()
        assert q["version"] == 1 and q["draft"] == draft()
        bad = write(c, "proposal.submit", submit_body(q, draft(criteria=[])), 1)
        assert bad.status_code == 422 and bad.json()["issues"][0]["pointer"] == "/payload/draft/criteria"
        assert write(c, "proposal.submit", submit_body(q), 1).status_code == 200
        r = c.get("intakes/" + i).json()
        assert r["review"]["data"]["origin"] == "manual"
        assert c.get("intakes/" + i, params={"proposal_id": uid()}).status_code == 404
        assert c.get("intakes/" + i, params={"proposal_id": r["review"]["id"]}).json() == r
        assert not any(counts(k).values())
