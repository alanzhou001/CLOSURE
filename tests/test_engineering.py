"""T34, T40 and T41. Isolated arithmetic fixtures, never the independently chosen live case."""

import json

import httpx
import pytest

from closure import code_case, crew_tools, engineering, model_access, runner
from closure.core import DomainError, digest, uid
from tests.test_m4_apply import loopback
from tests.test_m4_connections import data, frames
from tests.test_m4_intakes import read
from tests.test_teamwork import approve, decide, fixture, propose, work


def case():
    return dict(
        id=uid(),
        file="func.py",
        source="def scale(x):\n    return x - 1\n",
        public=[dict(args=[2], expected=4), dict(args=[0], expected=0)],
        holdout=[dict(args=[-72], expected=-144)],
        repository=digest(uid()),
        hosts={
            host: dict(executable="/unused/" + host, sha256=digest(host), version="1.2.3")
            for host in ("codex", "claude")
        },
    )


def example(k, people):
    current = case()
    k.settings.engineering = current
    doc = work(k, current["source"], columns=[], engineering=code_case.check(current))
    doc["goal"] = "实现二倍缩放并独立审阅。"
    for t, c, method, person in zip(
        doc["tasks"], doc["criteria"], ("patch", "inspect"), people, strict=True
    ):
        t.update(method=method, objective=doc["goal"], assignee_id=person)
        c["text"] = crew_tools.METHODS[method]
    return doc


def test_t40_manifest_immutable_and_reproduces_failure(tmp_path):
    item = case()
    path = tmp_path / "case"
    path.write_text(json.dumps(item))
    path.chmod(0o644)
    with pytest.raises(ValueError):
        code_case.lock(path)
    path.chmod(0o600)
    pin = code_case.check(code_case.lock(path))
    assert pin == code_case.check(item)
    changed = dict(item, source="def scale(x):\n    return x * 2\n")
    with pytest.raises(ValueError, match="no public regression"):
        code_case.check(changed)
    with pytest.raises(ValueError, match="overlaps"):
        code_case.check(dict(item, holdout=item["public"]))
    proposed = dict(source="def scale(x):\n    return x * 2 if x > 0 else 0\n", reason="示例")
    delta, _ = engineering._render(item, "patch", {}, json.dumps(proposed))
    report = code_case.regression(item, delta)
    assert report["public"]["passed"] == 2 and not code_case.passed(report)
    assert report["holdout"]["passed"] == 0
    assert report["before"] == digest(item["source"])
    assert "holdout" not in str(
        engineering.prepare(
            item, "patch", dict(source=item["source"], objective="test", feedback="", inbox=[])
        )
    )
    with pytest.raises(ValueError):
        code_case.regression(item, delta.replace("func.py", "other.py"))


@pytest.mark.parametrize(
    "expr,reason",
    [
        ("1 if x>0 else open('unselected.txt')", "unsupported expression"),
        ("x.__class__", "unsupported expression"),
        ("x ** 10000", "unsupported expression"),
        ("sum(x)", "unsupported expression"),
        ("max(x, 'x')", "bounded integer required"),
        ("True", "bounded integer required"),
        ("f(x)", "unsupported expression"),
        ("x; return x", "one return statement required"),
        ("x if x==0 else (lambda: 1)()", "unsupported expression"),
        ("x + x\nimport os", "one definition required"),
        ("x\\", "invalid syntax"),
        ("abs(0,1)", "unsupported expression"),
    ],
)
def test_t40_ignores_hostile_repository_instructions(expr, reason):
    with pytest.raises(ValueError) as rejected:
        code_case.expression(f"def scale(x):\n    return {expr}\n")
    assert str(rejected.value) == reason


def test_t34_t40_t41_separate_execution_and_review(kernel, tmp_path, monkeypatch):
    k = kernel
    notices = []

    async def transport(req):
        payload = json.loads(req.content)
        text = payload["messages"][-1]["content"]
        answer = "OK"
        if text.startswith("{"):
            obj = json.loads(text)
            assert "holdout" not in text and "-144" not in text and "executable" not in text
            if "patch" in obj:
                assert obj["diff"].startswith("--- a/func.py\n")
                answer = crew_tools.compact(
                    dict(verdict="approve", patch=obj["patch"], reason="复查了负数边界。")
                )
            else:
                answer = crew_tools.compact(
                    dict(source="def scale(x):\n    return x * 2\n", reason="按参数双倍计算。")
                )
        return httpx.Response(200, content=data(frames(answer, model=payload["model"])))

    def isolated(case, method, plan, messages, *, active, send, audit, grant):
        assert active() and len(grant) == 64 and messages[0]["role"] == "system"
        kind = code_case.HOSTS[method]
        notices.append(kind)
        value = send()
        audit.update(
            host=kind,
            status="succeeded",
            probe="available",
            calls=1,
            version="1.2.3",
            binary=digest(kind),
            reply=engineering._sha(value),
            resumable=False,
            bridge=dict(completed=True, error=None),
        )
        return value

    a, calls, people = fixture(k, tmp_path, monkeypatch, providers=(model_access.NANO, "deepseek-flash"))
    k.settings.models.transport = httpx.MockTransport(transport)
    monkeypatch.setattr(engineering, "host", isolated)
    doc = example(k, people)
    proposal = propose(k, a, doc)
    approve(k, a, proposal)
    with loopback(k):
        runner.tick(k, True)
    assert notices == ["codex", "claude"]
    delivery = read(k, a, proposal["intake_id"])["delivery"]
    assert delivery["state"] == "submitted"
    [p, r] = [json.loads(row["output"]) for row in delivery["tasks"]]
    assert p["evidence"]["tests"]["holdout"]["passed"] == 1
    assert p["evidence"]["tests"]["baseline"]["passed"] == 0
    assert p["evidence"]["diff"] == r["evidence"]["diff"]
    assert r["evidence"]["verdict"] == "approve"
    assert delivery["calls"] == 2
    decide(k, a, delivery)
    assert read(k, a, proposal["intake_id"])["delivery"]["state"] == "accepted"


def test_t40_approval_does_not_survive_case_change(kernel, tmp_path, monkeypatch):
    k = kernel
    a, calls, people = fixture(k, tmp_path, monkeypatch)
    proposal = propose(k, a, example(k, people))
    k.settings.engineering["hosts"]["claude"]["version"] = "5.0.0"
    with pytest.raises(DomainError):
        approve(k, a, proposal)
    assert not k.rows("projects") and len(calls) == 2


def test_t40_reviewer_must_be_independent(kernel, tmp_path, monkeypatch):
    k = kernel
    a, calls, people = fixture(k, tmp_path, monkeypatch)
    with pytest.raises(DomainError):
        propose(k, a, example(k, [people[0]] * 2))
    assert len(calls) == 2
