"""T18. This module must never launch the real reader, even in a production checkout."""

import json
import sys
import time
from copy import deepcopy
from pathlib import Path

import pytest

from tests.test_runtime_effects import approve, gateway_claim, prepare, reconcile
from tests.test_runtime_transactions import calls


def test_t18_reference_descriptor_pinned_without_launch():
    from closure import mcp_adapter as mcp
    from closure import mcp_reader
    from closure.core import digest

    plan = mcp.prepare()
    assert plan["tool_digest"] == digest(mcp_reader.TOOL)
    assert plan["protocol"] == mcp_reader.PROTOCOL
    assert plan["server"] == mcp_reader.SERVER["name"]
    assert mcp.VERSION == mcp_reader.SERVER["version"]
    assert plan["tool"] == mcp_reader.TOOL["name"]
    assert tuple(mcp_reader.FILES) == ("v1", "v2")
    assert mcp._argv() == (
        sys.executable,
        "-I",
        "-S",
        "-B",
        "-u",
        str(Path(mcp_reader.__file__).resolve()),
    )


@pytest.fixture
def stub(monkeypatch, tmp_path):
    from closure import mcp_adapter as mcp

    trace = tmp_path / "trace"
    monkeypatch.setenv("CLOSURE_TEST_SECRET", "DO-NOT-PASS")
    script = Path(__file__).parent / "fixtures" / "m2_mcp_stdio.py"
    mode = ["normal"]

    def methods():
        return trace.read_text().splitlines() if trace.exists() else []

    monkeypatch.setattr(
        mcp, "_argv", lambda: (sys.executable, "-I", "-S", "-B", "-u", str(script), mode[0], str(trace))
    )
    return mcp, methods, mode


@pytest.mark.parametrize("edition,mode", [("v1", "normal"), ("v2", "paged")])
def test_t18_discovery_authority_and_result(stub, edition, mode):
    from closure.core import digest

    mcp, methods, modes = stub
    modes[0] = mode
    observed = []
    plan = mcp.prepare(edition)

    def grant(stage, actual):
        assert actual == plan and actual is not plan
        observed.append(stage)
        assert ("tools/list" in methods()) == (stage == "call")
        assert "tools/call" not in methods()

    result = mcp.read(plan, authorize=grant)
    assert observed == ["probe", "call"]
    assert methods() == ["initialize", "notifications/initialized", "tools/list"] + (
        ["tools/list"] if mode == "paged" else []
    ) + ["tools/call"]
    expected = json.loads(
        (Path(__file__).parents[1] / "examples/m1-reproduction/oracle.json").read_text()
    )[edition]
    assert plan["protocol"] == "2025-11-25"
    assert plan["server"] == "closure-m1-reader"
    assert plan["tool"] == "verify_csv"
    assert plan["arguments"] == {"edition": edition}
    assert plan["plan_digest"] == digest({k: v for k, v in plan.items() if k != "plan_digest"})
    assert result == expected["A"] | {
        "edition": edition,
        "sha256": expected["input_sha256"],
        **{k: plan[k] for k in ("protocol", "tool_digest", "plan_digest")},
    }


@pytest.mark.parametrize("stage", ["probe", "call"])
def test_t18_decision_denies_even_after_approved_discovery(stub, stage):
    mcp, methods, _ = stub

    def deny(name, plan):
        if name == stage:
            raise PermissionError("revoked")

    with pytest.raises(PermissionError, match="revoked"):
        mcp.read(mcp.prepare(), authorize=deny)
    assert ("tools/list" in methods()) == (stage == "call")
    assert "tools/call" not in methods()


@pytest.mark.parametrize(
    "opts",
    [
        {"timeout": 0},
        {"timeout": float("inf")},
        {"timeout": float("nan")},
        {"authorize": lambda *_: False},
        {"cancelled": lambda: True},
    ],
)
def test_t18_no_subprocess_before_validation_and_probe_permission(stub, opts, monkeypatch):
    mcp, methods, _ = stub
    monkeypatch.setattr(mcp, "_open", lambda: pytest.fail("unauthorized launch"))
    with pytest.raises(mcp.MCPError) as e:
        mcp.read(mcp.prepare(), **({"authorize": lambda *_: None} | opts))
    assert not e.value.sent and not methods()


def test_t18_peer_revokes_discovery_during_call_authorization(stub):
    mcp, methods, modes = stub
    modes[0] = "late_change"

    def authorize(stage, plan):
        if stage == "call":
            deadline = time.monotonic() + 2
            while "invalidated" not in methods() and time.monotonic() < deadline:
                time.sleep(0.005)
            assert "invalidated" in methods()

    with pytest.raises(mcp.MCPError) as e:
        mcp.read(mcp.prepare(), authorize=authorize)
    assert not e.value.sent and "tools/call" not in methods()


@pytest.mark.parametrize(
    "key,value",
    [
        ("arguments", {"edition": "../../.env"}),
        ("arguments", {"edition": "v1", "path": "secrets"}),
        ("arguments", {"edition": "v2"}),
        ("arguments", {"edition": True}),
        ("server", "http://example.invalid"),
        ("tool", "simulator.copy"),
        ("tool_digest", "f" * 64),
        ("plan_digest", "a" * 64),
        ("command", "other"),
    ],
)
def test_t18_malformed_or_changed_plan_never_probes(stub, key, value):
    mcp, methods, _ = stub
    with pytest.raises(mcp.MCPError) as e:
        mcp.read(mcp.prepare() | {key: value}, authorize=lambda *_: pytest.fail("probe bypass"))
    assert not e.value.sent and not methods()


@pytest.mark.parametrize("mutation", ["caller", "callback"])
def test_t18_mutation_at_authorization_is_not_sent(stub, mutation):
    mcp, methods, _ = stub
    plan = mcp.prepare()

    def authorize(stage, scope):
        if stage == "call":
            (plan if mutation == "caller" else scope)["arguments"]["edition"] = "v2"

    with pytest.raises(mcp.MCPError) as e:
        mcp.read(plan, authorize=authorize)
    assert not e.value.sent and "tools/call" not in methods()


@pytest.mark.parametrize(
    "mode,sent",
    [
        ("protocol", False),
        ("server", False),
        ("no_tools", False),
        ("only_malicious", False),
        ("description", False),
        ("schema", False),
        ("duplicate", False),
        ("cursor_cycle", False),
        ("changed", False),
        ("oversized", False),
        ("duplicate_key", False),
        ("boolean_id", False),
        ("reverse", False),
        ("bad_json", False),
        ("error", True),
        ("tool_error", True),
        ("stdout_eof", True),
        ("extra_fields", True),
        ("different_text", True),
        ("wrong_hash", True),
        ("wrong_result", True),
    ],
)
def test_t18_untrusted_peer_data_cannot_instruct_or_escape(stub, mode, sent):
    mcp, methods, modes = stub
    modes[0] = mode
    decisions = []
    with pytest.raises(mcp.MCPError) as e:
        mcp.read(mcp.prepare(), authorize=lambda name, _: decisions.append(name))
    assert e.value.sent is sent and "DO-NOT-TRUST" not in str(e.value)
    assert decisions == (["probe", "call"] if sent else ["probe"])
    assert methods().count("tools/call") == int(sent)


@pytest.mark.parametrize(
    "mode,cancel,expected",
    [
        ("hold_initialize", True, "MCP_CANCELLED"),
        ("hold_list", True, "MCP_CANCELLED"),
        ("hold_call", True, "MCP_CANCELLED"),
        ("hold_call", False, "MCP_TIMEOUT"),
    ],
)
def test_t18_cancellation_bound_to_inflight_rpc_no_repeat(stub, mode, cancel, expected):
    mcp, methods, modes = stub
    modes[0] = mode
    with pytest.raises(mcp.MCPError) as e:
        mcp.read(
            mcp.prepare(),
            authorize=lambda *_: None,
            timeout=2 if cancel else 0.6,
            cancelled=lambda: cancel and "waiting" in methods(),
        )
    assert e.value.code == expected and e.value.sent == (mode == "hold_call")
    assert methods().count("tools/call") == int(e.value.sent)
    assert methods()[-1] == ("waiting" if mode == "hold_initialize" else "notifications/cancelled")


@pytest.mark.parametrize("fault", [None, "lost_receipt", "no_effect", "revoke"])
def test_t18_mcp_simulated_write_uses_only_existing_approval_dispatch_and_ledger(kernel, fault):
    from closure import budget, effects
    from closure import mcp_adapter as mcp
    from closure.core import DomainError, digest
    from closure.simulator import Receiver

    world, gateway, action = prepare(kernel)
    [run] = world.schedule()
    lease, actor = world.claim()
    charge = kernel.atomic(lambda tx: budget.begin(tx, run["id"], "author"))
    kernel.atomic(lambda tx: budget.settle(tx, charge, 1))
    receiver = Receiver(kernel.settings.receiver)
    request = {
        "jsonrpc": "2.0",
        "id": 7,
        "method": "tools/call",
        "params": {"name": "simulator.copy", "arguments": action},
    }
    frozen = digest(request["params"])

    def submit(message, expected=frozen):
        return kernel.atomic(
            lambda tx: mcp.request_copy(
                tx,
                tx.get("runs", run["id"]),
                fence=lease["fence"],
                slot="copy",
                request=message,
                expected_digest=expected,
            ),
            actor=actor,
        )

    for key, value in [
        ("target", action["target"] | {"slot": "elsewhere"}),
        ("mode", "live"),
        ("params", action["params"] | {"copies": 2}),
        ("tool_revision", 2),
    ]:
        changed = deepcopy(request)
        changed["params"]["arguments"][key] = value
        with pytest.raises(DomainError):
            submit(changed)
        if key != "target":
            with pytest.raises(DomainError):
                submit(changed, digest(changed["params"]))
    assert not kernel.rows("approvals") and not kernel.rows("effects")
    response = submit(request)
    [approval] = kernel.rows("approvals")
    assert response["id"] == 7 and response["result"]["structuredContent"] == {
        "approval_id": approval["id"],
        "state": "pending",
    }
    intent = approval["data"]["intent_id"]
    assert approval["data"]["object"]["action"] == action
    with pytest.raises(DomainError):
        submit(request)
    assert not world.schedule() and not receiver.receipts(intent)
    approve(kernel, approval)
    dispatch = gateway_claim(kernel, world, gateway)
    assert not receiver.receipts(intent)
    if fault == "revoke":
        row = kernel.row("approvals", approval["id"])
        kernel.command(
            "approval.revoke", {"approval_id": row["id"], "reason": "cancel copy"}, row["version"]
        )
        with pytest.raises(DomainError):
            effects.dispatch(kernel, dispatch)
        assert not receiver.receipts(intent)
        assert kernel.row("effects", intent)["data"]["attempts"] == []
        return
    attempt = effects.dispatch(kernel, dispatch, fault=fault)
    with pytest.raises(DomainError):
        effects.dispatch(kernel, dispatch)
    [effect] = kernel.rows("effects")
    assert effect["id"] == intent and len(effect["data"]["attempts"]) == 1
    if fault == "lost_receipt":
        [proof] = receiver.receipts(intent)
        assert calls(kernel)["unsettled"] == 1
        reconcile(kernel, dispatch, proof)
        assert calls(kernel)["unsettled"] == 1
    elif fault == "no_effect":
        assert not receiver.receipts(intent)
        reconcile(kernel, dispatch, attempt["evidence"][0], retry=True)
        [replacement] = [a for a in kernel.rows("approvals") if a["data"]["status"] == "pending"]
        assert replacement["id"] != approval["id"]
        approve(kernel, replacement)
        effects.dispatch(kernel, gateway_claim(kernel, world, gateway))
    else:
        assert calls(kernel)["settled"] == 2
    assert len(receiver.receipts(intent)) == 1
    assert kernel.row("effects", intent)["data"]["status"]["state"] == "confirmed"
