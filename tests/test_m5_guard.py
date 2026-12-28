"""T31, T34, T41. Negative checks of the isolated trial, no account or network."""

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import json

import pytest

from closure import chat_gateway, crew_tools, model_access
from closure.core import DomainError, digest
from scripts.m5_guard import (
    FIXED_PROBES,
    LIMIT,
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
    upper_micro,
    upper_total,
)
from scripts.m5_series import difference
from scripts.verify_m5 import reconcile, ui_attempts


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
        accepted = sum(pool.map(send, [(m, i) for i in range(CAP + 4) for m in (FLASH, NANO)]))
    rows = journal(tmp_path)
    assert accepted == len(rows) < 2 * CAP
    counts = totals(rows)
    assert max(counts["deepseek"], counts["openai"]) <= CAP
    assert LIMIT - 4916 < upper_total(rows) <= LIMIT
    bill, _ = reconcile(tmp_path, rows, False)
    assert bill["conservative_micro"] == upper_total(rows) and bill["unresolved"] == accepted
    with pytest.raises(RuntimeError):
        reconcile(tmp_path, rows, True)
    with pytest.raises(DomainError, match="IDEMPOTENCY"):
        journal(tmp_path, rows[0])


def test_t34_t41_upper_bound_requires_exact_probe_and_preserves_per_provider_caps(tmp_path):
    card()
    for model, full, fixed in ((FLASH, 4916, 2535), (NANO, 3738, 2151)):
        other = FLASH if model == NANO else NANO
        spoofed = entry(model, 0) | {"purpose": "probe", "request": FIXED_PROBES[other]}
        assert upper_micro(spoofed) == full
        for i in range(CAP):
            row = entry(model, i) | {"request": FIXED_PROBES[model]}
            assert upper_micro(row) == fixed
            journal(tmp_path, row)
        with pytest.raises(DomainError, match="BUDGET_EXCEEDED"):
            journal(tmp_path, entry(model, CAP) | {"request": FIXED_PROBES[model]})
    rows = journal(tmp_path)
    assert len(rows) == 200
    assert upper_total(rows) == 468600
    assert totals(rows)["reserved_micro_usd"] == 200 * PER_CALL


def test_t34_t41_metered_rejected_plan_is_not_a_success(tmp_path):
    record = entry(NANO, 0) | dict(connection=digest("planner"))
    call = record | dict(
        state="failed",
        reason="SCOPE_DENIED",
        ledger="confirmed",
        matched=True,
        input_tokens=708,
        output_tokens=548,
        reported_model=NANO,
        receipt="rejected-response",
        started_at="2026-01-01T00:00:00Z",
        ended_at="2026-01-01T00:00:04Z",
    )

    def bill(passed):
        (tmp_path / "usage.json").write_text(json.dumps(dict(calls=[call], projects=1, ledger_entries=1)))
        return reconcile(tmp_path, [record], passed)[0]

    result = bill(False)
    assert result["settled"] == 1 and result["unresolved"] == 0
    assert result["estimated_micro"] == result["conservative_micro"] == 827
    with pytest.raises(RuntimeError, match="Unapproved response"):
        bill(True)
    for key, bad in [
        ("reported_model", FLASH),
        ("reason", "TIMEOUT"),
        ("receipt", ""),
        ("input_tokens", -1),
        ("request", "drift"),
    ]:
        previous = call[key]
        call[key] = bad
        with pytest.raises(RuntimeError):
            bill(False)
        call[key] = previous


def test_t34_t41_shared_account_never_subtracts_a_changed_call_or_earlier_project():
    def workspace(n):
        return {
            "usage": dict(
                projects=n,
                ledger_entries=n,
                calls=[dict(work=digest(str(i)), receipt=f"r{i}") for i in range(n)],
            ),
            "resources": dict(
                turns=[dict(id=str(i)) for i in range(n)],
                projects=[dict(id=f"p{i}", state="accepted") for i in range(n)],
                connections=[dict(id="verified", version=2)],
            ),
        }

    first, second = workspace(1), workspace(2)
    delta, bill = difference(first, second)
    assert bill["projects"] == bill["ledger_entries"] == len(bill["calls"]) == 1
    assert bill["calls"][0]["receipt"] == "r1" and delta["projects"][0]["id"] == "p1"
    assert len(second["usage"]["calls"]) == len(second["resources"]["projects"]) == 2
    for key, attr, value in (
        ("projects", "state", "tampered"),
        ("connections", "version", 3),
        ("turns", "id", "substitute"),
    ):
        changed = workspace(2)
        changed["resources"][key][0][attr] = value
        with pytest.raises(RuntimeError, match="Changed previous"):
            difference(first, changed)
    for i in range(2):
        changed = workspace(2)
        changed["usage"]["calls"][i]["work"] = digest("substitute")
        with pytest.raises(RuntimeError, match="Changed previous|Unattributed"):
            difference(first, changed)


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


def test_t33_t41_retry_requires_authority_receipts_and_failed_predecessor():
    """A second invocation may not be disguised as a model-format retry."""
    access = dict(connection_id="x", connection_version=3, model=FLASH, provider="deepseek")
    assignment = dict(key="a", method="compare", calls=4, micro=4 * PER_CALL, **access)
    app = dict(id="p", meta=dict(work=dict(assignments=[assignment]), mapping={"a": "t"}))
    app["meta"]["history"] = [dict(event="old", task_id="t", why=crew_tools.REPORT_RETRY)]
    task = dict(id="t", data=dict(supersedes_id=None), meta=dict(accepted_run_id="new"))
    runs = []
    turns = {}
    for n, run in enumerate(["old", "new"]):
        ids = [run + step for step in ("request", "report")]
        runs.append(
            dict(
                id=run,
                data=dict(
                    task_id="t",
                    state="succeeded" if n else "failed",
                    error_code=None if n else "INVALID_INPUT",
                    result_refs=["output"] if n else [],
                    attempt=n + 1,
                ),
                meta=dict(
                    method="compare",
                    turn_ids=ids,
                    started_at=f"2026-01-01T00:0{2 * n}:00Z",
                    ended_at=f"2026-01-01T00:0{2 * n + 1}:00Z",
                ),
            )
        )
        for key, step in zip(ids, ["request", "report"], strict=True):
            turns[key] = dict(
                meta=dict(step=step),
                data=dict(run_id=run, application_id="p", purpose="execution", **access),
            )
    c = dict(tasks=[task], runs=runs, reviews=[])
    assert ui_attempts(c, app, turns, "manual") == {"invalid_response": 1}
    for record, field, invalid, reason in [
        (turns["oldreport"]["data"], "connection_version", 2, "Unapproved attempt"),
        (turns["oldrequest"]["data"], "run_id", "new", "Unapproved attempt"),
        (runs[0]["data"], "error_code", "TIMEOUT", "Unexplained or unresolved"),
        (runs[0]["data"], "result_refs", ["leak"], "Unexplained or unresolved"),
        (runs[0]["meta"], "ended_at", runs[1]["meta"]["ended_at"], "Overlapping"),
        (app["meta"], "history", [], "Missing format feedback"),
        (assignment, "calls", 3, "Role budget"),
        (assignment, "micro", 4 * PER_CALL - 1, "Role budget"),
        (task["meta"], "accepted_run_id", "old", "unaccepted"),
    ]:
        real = record[field]
        record[field] = invalid
        with pytest.raises(RuntimeError, match=reason):
            ui_attempts(c, app, turns, "manual")
        record[field] = real
    turns["orphan"] = turns["oldrequest"]
    with pytest.raises(RuntimeError, match="Extra execution"):
        ui_attempts(c, app, turns, "manual")


def test_t31_t32_t34_report_shape_cannot_supply_or_replace_an_answer(tmp_path):
    from copy import deepcopy

    from jsonschema import Draft202012Validator
    from closure.crosscheck import check_signals

    sample = generate()["a"]
    guard = Guard(
        tmp_path, "local", dict(sample=sample, route="manual"), lambda: defaultdict(list), lambda: []
    )
    policy = {"columns": sample["columns"]}
    request = crew_tools.tool_request("compare", policy, sample["csv"], [])
    evidence, value = crew_tools.run(request, "compare", policy, sample["csv"], [])
    receipt = "7111976514ec1296"
    messages = crew_tools.finding_messages("compare", goal(sample), evidence, value, receipt, "")
    payload = model_access.managed_request(messages, NANO, report=True)
    fmt = payload["response_format"]
    assert fmt["type"] == "json_schema" and fmt["json_schema"]["strict"] is True
    schema = fmt["json_schema"]["schema"]
    Draft202012Validator.check_schema(schema)
    validate = Draft202012Validator(schema).is_valid
    assert schema["properties"]["receipt"] == schema["properties"]["value"] == {"type": "string"}
    assert receipt not in str(schema) and value not in str(schema)
    guard.check(payload)
    correct = dict(
        receipt=receipt, value=value, signals=["up/full", "down/gap"], finding="只核对完整配对。"
    )
    assert validate(correct) and check_signals("compare", evidence, correct)
    for bad in [["up", "down/gap"], ["up/full"], ["up/full", "down/gap", "empty"]]:
        result = dict(correct, signals=bad)
        assert not validate(result)
        with pytest.raises(ValueError):
            crew_tools.artifact("compare", result, receipt, evidence)
    wrong = dict(correct, signals=["down/full", "down/gap"])
    assert validate(wrong) and not check_signals("compare", evidence, wrong)
    assert not validate(correct | {"owner": "approved"})
    for field in correct:
        assert not validate({k: v for k, v in correct.items() if k != field})
    changed = deepcopy(payload)
    changed["response_format"]["json_schema"]["schema"]["properties"]["signals"]["items"]["enum"] = ["up"]
    for forged in (changed, model_access.managed_request(messages, NANO)):
        with pytest.raises(DomainError, match="SCOPE_DENIED"):
            guard.check(forged)
    assert "response_format" not in model_access.managed_request(chat_gateway.PROBE, NANO)
    assert "response_format" not in model_access.managed_request(messages, FLASH, report=True)
    assert "response_format" not in model_access.managed_request(messages, NANO)
    summary = crew_tools.finding_messages("memo", "版本校验", {"excerpt": "abc"}, "3", receipt, "")
    assert "signals" not in crew_tools.report_format(summary)["json_schema"]["schema"]["properties"]
    with pytest.raises(DomainError) as over:
        model_access.managed_request(
            crew_tools.finding_messages(
                "compare", "x" * chat_gateway.MAX_BODY, evidence, value, receipt, ""
            ),
            NANO,
            report=True,
        )
    assert over.value.code == "BUDGET_EXCEEDED"


def test_t35_t38_t41_joint_control_cannot_substitute_task_or_material(tmp_path):
    from scripts.verify_m5 import paired_checks

    seeds = generate()
    paths, scenarios = {}, {}
    for name, key in [("manual", "a"), ("fallback", "a"), ("fault", "c")]:
        folder = tmp_path / name
        folder.mkdir()
        paths[name] = folder
        sample = seeds[key]
        (folder / "trial.json").write_text(json.dumps(dict(sample=sample)))
        scenarios[name] = dict(
            source=digest(sample),
            answer=name,
            providers=["openai"] if name == "fallback" else ["deepseek", "openai"],
        )
        task = dict(method="compare", objective="compare", covers=["C1"], depends_on=[])
        note = dict(method="synthesis", objective="report", covers=["C2"], depends_on=["A"])
        draft = dict(
            goal="test",
            criteria=["C1", "C2"],
            tasks=[task, note],
            orchestration=dict(columns=sample["columns"], max_calls=8, max_micro_usd=40000),
        )
        meta = dict(draft=draft, work=dict(assignments=[dict(tool="table"), dict(tool="handoff")]))
        (folder / "chain.json").write_text(
            json.dumps(dict(proposals=[dict(meta=meta)], applications=[dict(meta=meta)]))
        )

    assert paired_checks(paths, scenarios)["solo_and_reprobe"] == "fallback"
    scenarios["fallback"]["source"] = "other"
    with pytest.raises(RuntimeError, match="control drift"):
        paired_checks(paths, scenarios)
    scenarios["fallback"]["source"] = scenarios["manual"]["source"]
    file = paths["fault"] / "chain.json"
    original = json.loads(file.read_text())
    original["proposals"][-1]["meta"]["draft"]["tasks"][1]["objective"] = "report changed"
    file.write_text(json.dumps(original))
    with pytest.raises(RuntimeError, match="Paired goals"):
        paired_checks(paths, scenarios)
