"""T30. Validate the isolated opt-in conversation test with only synthetic local inputs."""

import json
from copy import deepcopy

import pytest

from closure.core import DomainError
from scripts import m4_planning_live as common
from scripts.m4_conversation_live import CONVERSATION, OPENING, SECOND, expected
from tests.test_m4_planning import plan_answer
from tests.test_m4_planning_receipt import debit


def test_t30_opt_in_isolation_caps_and_failed_attempts(tmp_path):
    trial = CONVERSATION
    assert trial.ledger != common.LEDGER
    assert trial.flag == "--allow-deepseek-public-12-max-usd-0.10"
    guard = common.Guard(tmp_path, lambda: [], trial)
    guard.limits(dict(max_calls=12, max_micro_usd=100000))
    for calls, cost in [(13, 100000), (12, 100001)]:
        with pytest.raises(DomainError):
            guard.limits(dict(max_calls=calls, max_micro_usd=cost))
    guard.admit(debit(0))
    with pytest.raises(DomainError):
        guard.admit(debit(1))
    for n in range(1, 12):
        common.journal(tmp_path, debit(n), trial=trial)
    with pytest.raises(DomainError, check=lambda e: e.code == "BUDGET_EXCEEDED"):
        common.journal(tmp_path, debit(12), trial=trial)
    assert len(common.journal(tmp_path, trial=trial)) == 12
    with pytest.raises(RuntimeError, match="remaining"):
        common.reserve_run(tmp_path, trial)


def test_t30_opt_in_forbids_an_eighth_call_and_any_private_context(tmp_path):
    prior = []
    guard = common.Guard(tmp_path, lambda: prior, CONVERSATION)
    for n in range(7):
        body = expected(prior)
        altered = deepcopy(body)
        altered["messages"][-1]["content"] += "private material"
        with pytest.raises(DomainError):
            guard.check(altered)
        with pytest.raises(DomainError):
            guard.admit(debit(n, altered))
        guard.check(body)
        guard.admit(debit(n, body))
        if n == 0:
            prior.append(None)
        elif n == 1:
            assert body["messages"][1]["content"] == OPENING
            prior.append("private answer outside planning")
        else:
            text = body["messages"][1]["content"]
            assert OPENING not in text and prior[1] not in text
            data = json.loads(text)
            assert data["file"] == (SECOND if n >= 5 else common.FILE)
            assert data.get("mode") == ("append_tasks_only" if n >= 5 else None)
            assert data["project_name"] == (common.NAME if n == 4 else "")
            assert (data["question"] is None) == (n in (2, 5))
            assert data["maximum"] == 2 and data["receiver"] == "coordinator"
            prior.append(json.dumps(plan_answer(data)))
    assert len(common.journal(tmp_path, trial=CONVERSATION)) == 7
    with pytest.raises(DomainError):
        guard.check(body)
    with pytest.raises(RuntimeError, match="remaining"):
        common.reserve_run(tmp_path, CONVERSATION)
