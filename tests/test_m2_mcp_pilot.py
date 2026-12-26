"""T18 gateway integration against a private PostgreSQL schema and the untrusted stdio fixture only."""

import json
import sys
from pathlib import Path

import pytest
from closure import mcp_adapter as mcp
from closure.core import DomainError, digest

from tests.test_m2_gateway import enable, permit
from tests.test_runtime_transactions import control, race


@pytest.fixture
def peer(monkeypatch, tmp_path):
    script = Path(__file__).parent / "fixtures" / "m2_mcp_stdio.py"
    trace = tmp_path / "trace"
    mode = ["normal"]
    monkeypatch.setattr(
        mcp, "_argv", lambda: (sys.executable, "-I", "-S", "-B", "-u", str(script), mode[0], str(trace))
    )
    return mode, lambda: trace.read_text().splitlines() if trace.exists() else []


def rule(k, **overrides):
    return permit(
        k,
        **(
            {
                "provider": "mcp",
                "purpose": "csv_read",
                "fields": ["edition"],
                "operations": ["probe", "call"],
                "max_calls": 4,
                "max_micro_usd": 0,
                "credential_env": None,
            }
            | overrides
        ),
    )


def advance(k, stage, passed=True):
    from closure import stages

    k.atomic(lambda tx: stages.record(tx, stage, passed, {"fixture": True}))


def ready(k, **overrides):
    enable(k, rule(k, **overrides))
    advance(k, "T16")
    advance(k, "T17")


def test_t18_gateway_exactly_two_precommitted_rows_per_edition(kernel, peer, monkeypatch):
    from closure.mcp_pilot import run_reader

    _, trace = peer
    ready(kernel)
    before_write = mcp._Session._write

    def inspect(self, method, *args):
        calls = kernel.rows("_m2_calls")
        assert calls[-1]["data"]["state"] == "reserved"
        assert calls[-1]["data"]["operation"] == ("call" if method == "tools/call" else "probe")
        return before_write(self, method, *args)

    monkeypatch.setattr(mcp._Session, "_write", inspect)
    for edition, total in [("v1", 20), ("v2", 24)]:
        result = run_reader(kernel, kernel.owner, edition)
        assert result["available"] and result["reason"] is None
        assert result["server"] == mcp.SERVER and result["tool"] == mcp.TOOL
        assert result["edition"] == edition and result["sum"] == total and result["mean"] == total / 4
        assert result["plan_digest"] == mcp.prepare(edition)["plan_digest"]
        assert "DO-NOT-TRUST" not in json.dumps(result) and "account" not in json.dumps(result)
        assert [c["operation"] for c in result["calls"]] == ["probe", "call"]
        for c in result["calls"]:
            entry = kernel.row("_m2_calls", c["id"])
            assert c["state"] == entry["data"]["state"] == "confirmed"
            assert entry["data"]["provider"] == "mcp"
            assert entry["data"]["payload_digest"] == digest({"edition": edition})
            assert entry["meta"]["plan_digest"] == result["plan_digest"]
            assert entry["data"]["input_tokens"] is None and entry["data"]["output_tokens"] is None
        with pytest.raises(DomainError):
            run_reader(kernel, kernel.owner, edition)
    assert len(kernel.rows("_m2_calls")) == 4 and trace().count("tools/call") == 2


@pytest.mark.parametrize(
    "cause",
    [
        "no_stage",
        "no_T17",
        "failed_T17",
        "withdrawn_T16",
        "wrong_actor",
        "invalid_edition",
        "disabled",
        "pause",
        "recovery",
        "no_probe",
        "no_call",
        "expiry",
        "budget",
        "scope",
    ],
)
def test_t18_gateway_denies_before_start(kernel, peer, cause):
    from closure.mcp_pilot import run_reader

    _, trace = peer
    changes = {
        "no_probe": {"operations": ["call"]},
        "no_call": {"operations": ["probe"]},
        "expiry": {"expires": "2000-01-01T00:00:00Z"},
        "budget": {"max_calls": 1},
        "scope": {"fields": []},
    }
    enable(kernel, rule(kernel, **changes.get(cause, {})))
    if cause != "no_stage":
        advance(kernel, "T16")
        if cause != "no_T17":
            advance(kernel, "T17", cause != "failed_T17")
    if cause == "withdrawn_T16":
        advance(kernel, "T16", False)
    if cause == "pause":
        control(kernel, True)
    if cause == "disabled":
        kernel.settings.permits.clear()
    if cause == "recovery":
        kernel.atomic(lambda tx: tx.private(tx.system)["meta"].update(recovery_id="pending"))
    with pytest.raises(DomainError):
        run_reader(
            kernel,
            kernel.internal if cause == "wrong_actor" else kernel.owner,
            "../../file" if cause == "invalid_edition" else "v1",
        )
    assert not trace() and not kernel.rows("_m2_calls")


@pytest.mark.parametrize("change", ["session", "stage", "policy", "pause"])
def test_t18_gateway_recheck_stops_revoked_call_after_discovery(kernel, peer, monkeypatch, change):
    from closure.mcp_pilot import run_reader

    _, trace = peer
    ready(kernel)
    actor = kernel.authenticate(kernel.pair(kernel.pairing()))
    discover = mcp._discover

    def revoke(session):
        discover(session)
        if change == "session":
            kernel.revoke_session(actor["session_id"])
        elif change == "stage":
            advance(kernel, "T17", False)
        elif change == "policy":
            kernel.settings.permits["mcp"] = rule(kernel, account="changed")
        else:
            control(kernel, True)

    monkeypatch.setattr(mcp, "_discover", revoke)
    with pytest.raises(DomainError):
        run_reader(kernel, actor, "v1")
    [row] = kernel.rows("_m2_calls")
    assert row["data"]["operation"] == "probe" and row["data"]["state"] == "confirmed"
    assert trace() == ["initialize", "notifications/initialized", "tools/list"]


@pytest.mark.parametrize(
    "mode,op", [("description", "probe"), ("stdout_eof", "call"), ("wrong_result", "call")]
)
def test_t18_gateway_no_fabricated_receipt_or_retry_after_unknown(kernel, peer, mode, op):
    from closure.mcp_pilot import run_reader

    modes, trace = peer
    ready(kernel)
    modes[0] = mode
    result = run_reader(kernel, kernel.owner, "v1")
    assert not result["available"] and result["reason"].startswith("MCP_") and "sha256" not in result
    last = kernel.rows("_m2_calls")[-1]["data"]
    assert last["operation"] == op and last["state"] == "unknown"
    assert last["receipt"] is None and last["actual_micro_usd"] is None
    assert "DO-NOT-TRUST" not in json.dumps(result)
    with pytest.raises(DomainError):
        run_reader(kernel, kernel.owner, "v2")
    assert trace().count("initialize") == 1 and trace().count("tools/call") == int(op == "call")


def test_t18_gateway_concurrent_duplicate_launches_once(kernel, peer):
    from closure.mcp_pilot import run_reader

    _, trace = peer
    ready(kernel)

    def read():
        try:
            return run_reader(kernel, kernel.owner, "v1")["available"]
        except DomainError:
            return False

    assert sorted(race(read, read)) == [False, True]
    assert trace().count("initialize") == 1 and trace().count("tools/call") == 1
