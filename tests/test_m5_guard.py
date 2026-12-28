"""T31, T34, T41. Negative checks of the isolated trial, no account or network."""

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import json

import pytest

from closure import chat_gateway, crew_tools, model_access
from closure.core import DomainError, digest
from scripts.m5_guard import (
    FLASH,
    NANO,
    SOURCES,
    CAP,
    PER_CALL,
    Guard,
    card,
    generate,
    goal,
    journal,
    totals,
)
from scripts.verify_m5 import reconcile


def entry(model, n):
    return dict(
        work=digest([model, n]),
        request=digest(["input", n]),
        model=model,
        provider=SOURCES[model][0],
        ceiling_micro_usd=PER_CALL,
    )


def test_t34_t41_concurrent_guard_includes_unknown_and_failed_attempts(tmp_path):
    card()

    def send(args):
        try:
            journal(tmp_path, entry(*args))
            return True
        except DomainError as exc:
            assert exc.code == "BUDGET_EXCEEDED"
            return False

    with ThreadPoolExecutor(max_workers=5) as pool:
        assert sum(pool.map(send, [(m, i) for i in range(CAP + 4) for m in (FLASH, NANO)])) == 120
    rows = journal(tmp_path)
    assert totals(rows) == dict(attempts=120, deepseek=60, openai=60, reserved_micro_usd=600000)
    bill, _ = reconcile(tmp_path, rows, False)
    assert bill["conservative_micro"] == 600000 and bill["unresolved"] == 120
    with pytest.raises(RuntimeError):
        reconcile(tmp_path, rows, True)
    with pytest.raises(DomainError, match="IDEMPOTENCY"):
        journal(tmp_path, rows[0])


def test_t34_guard_fails_closed_before_send(tmp_path):
    seed = generate()
    sample = seed["a"]
    gate = Guard(
        tmp_path, "local", dict(sample=sample, route="manual"), lambda: defaultdict(list), lambda: []
    )
    req = crew_tools.request_messages(
        "compare", dict(columns=sample["columns"]), goal(sample), sample["csv"], [], ""
    )
    payload = chat_gateway.request(req, model=FLASH, max_output=model_access.OUTPUT)
    gate.check(payload)
    with pytest.raises(DomainError):
        gate.admit(entry(FLASH, 0))
    for bad in [
        dict(model="openai"),
        dict(max_tokens=100000),
        dict(extra_body="unknown"),
        dict(messages=req[:1] + [dict(req[-1], content='{"task":"private"}')]),
    ]:
        with pytest.raises(DomainError):
            gate.check(payload | bad)
    gate.admit(entry(FLASH, 1) | dict(request=digest(payload)))
    assert len(journal(tmp_path)) == 1
    file = tmp_path / "attempts.jsonl"
    data = json.loads(file.read_text())
    data["work"] = digest("different")
    file.write_text(json.dumps(data) + "\n")
    with pytest.raises(DomainError):
        journal(tmp_path)


def test_t31_t41_two_distinct_inputs_and_blind_correction():
    seed = generate()
    a, b, c = [seed[k] for k in "abc"]
    assert goal(a) == goal(c) != goal(b) and a["csv"] != c["csv"]
    assert a["columns"] == c["columns"] != b["columns"]
    for sample in (a, b, c):
        table = crew_tools.difference(sample["csv"], sample["columns"])
        assert [
            [r["group"], str(r["n"]), str(r["missing"]), r["delta"], r["unit"]] for r in table["rows"]
        ] == sample["reference"]
    assert c["reference"][0][3] != a["reference"][0][3] != b["reference"][0][3]
