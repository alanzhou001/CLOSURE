"""T29. The opt-in driver is tested only with local data in this file."""

from copy import deepcopy
import json

import pytest

from closure.core import DomainError, digest
from scripts import m4_planning_live as live
from tests.test_m4_planning import plan_answer


def debit(i, body=None):
    return dict(
        work=digest(i),
        request=digest(body or live.expected([])),
        provider="deepseek",
        ceiling_micro_usd=5000,
    )


def test_t29_no_implicit_renewal_or_retry_after_provider_failure(tmp_path):
    prior = []
    guard = live.Guard(tmp_path, lambda: prior)
    guard.admit(debit(1))  # Failure after the journal write, before a reply.
    with pytest.raises(DomainError):
        guard.admit(debit(2))
    assert live.reserve_run(tmp_path) == 1
    for i in range(2, 17):
        live.journal(tmp_path, debit(i))
    assert len(live.journal(tmp_path)) == 16
    with pytest.raises(DomainError):
        live.journal(tmp_path, debit(17))
    with pytest.raises(RuntimeError, match="remaining"):
        live.reserve_run(tmp_path)
    assert len(live.journal(tmp_path)) == 16


def test_t29_missing_or_replaced_receipt_stops_another_run(tmp_path):
    attempt = tmp_path / "attempt-1"
    attempt.mkdir()
    items = live.journal(tmp_path, debit(1))
    with pytest.raises(RuntimeError, match="interrupted"):
        live.reserve_run(tmp_path)
    live.write(attempt / "counts.json", dict(after=1, journal=digest(items)))
    assert live.reserve_run(tmp_path) == 1
    with pytest.raises(DomainError):
        live.journal(tmp_path, debit(1))
    (tmp_path / "attempts.jsonl").write_text(json.dumps(debit(2)) + "\n")
    with pytest.raises(RuntimeError, match="changed"):
        live.reserve_run(tmp_path)
    assert len(live.journal(tmp_path)) == 1


@pytest.mark.parametrize(
    "field",
    [
        "file",
        "feedback",
        "contact",
        "receiver",
        "goal",
        "methods",
        "tool",
        "model",
        "limit",
        "question",
        "system",
    ],
)
def test_t29_payload_fence_covers_full_request_not_just_prompt(tmp_path, field):
    prior = [None]
    guard = live.Guard(tmp_path, lambda: prior)
    body = live.expected(prior)
    guard.check(body)
    changed = deepcopy(body)
    if field == "system":
        changed["messages"][0]["content"] += "Unrelated"
    elif field in ("model", "limit", "tool"):
        changed[field] = "Unapproved"
    else:
        message = changed["messages"][1]
        data = json.loads(message["content"])
        data[field] = "Unapproved"
        message["content"] = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    with pytest.raises(DomainError):
        guard.check(changed)
    with pytest.raises(DomainError):
        guard.admit(debit(1, changed))
    assert not live.journal(tmp_path)


def test_t29_trial_caps_and_synthetic_context_only(tmp_path):
    prior = []
    guard = live.Guard(tmp_path, lambda: prior)
    for calls, cost in [(17, 100000), (6, 200001)]:
        with pytest.raises(DomainError):
            guard.limits(dict(max_calls=calls, max_micro_usd=cost))
    for idx in range(len(live.SEQUENCE)):
        body = live.expected(prior)
        guard.check(body)
        guard.admit(debit(idx, body))
        if idx == 0:
            prior.append(None)
            continue
        content = json.loads(body["messages"][1]["content"])
        assert content["file"] == live.FILE and content["goal"] == live.GOAL
        assert content["receiver"] == live.SEQUENCE[idx]
        assert bool(content["feedback"]) == (idx == 3)
        assert bool(content["question"]) == (idx not in (1, 4, 6))
        prior.append(json.dumps(plan_answer(content)))
    with pytest.raises(DomainError):
        guard.check(body)
    assert len(live.journal(tmp_path)) == 8 and live.reserve_run(tmp_path) == 8
