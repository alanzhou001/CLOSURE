"""T18 owner-triggered read. Discovery and invocation each consume one gateway reservation."""

import time

from . import gateway, mcp_adapter, stages
from .core import OWNER, DomainError, digest, parse, require
from .kernel import current


def _authority(tx, actor, arguments):
    require(actor and actor.get("role") == "O" and actor.get("id") == OWNER, "SCOPE_DENIED")
    original = tx.actor
    try:
        tx.actor = actor
        current(tx)
    finally:
        tx.actor = original
    for stage in ("T16", "T17"):
        stages.require_passed(tx, stage)
    gateway.policy(tx, "mcp", "probe", arguments)
    rule = gateway.policy(tx, "mcp", "call", arguments)
    binding = digest(
        {
            "policy": stages.fingerprint(tx),
            "stages": [stages.latest(tx, key)["seq"] for key in ("T16", "T17")],
        }
    )
    return binding, min(rule.max_seconds, (parse(rule.expires) - tx.now).total_seconds())


def run_reader(k, actor, edition="v1"):
    """Run the fixed stdio probe and call. No externally supplied transport or process."""
    require(type(edition) is str and edition in ("v1", "v2"))
    plan = mcp_adapter.prepare(edition)
    arguments = plan["arguments"]
    generation, timeout = k.atomic(lambda tx: _authority(tx, actor, arguments))
    proof = {
        "server": plan["server"],
        "version": mcp_adapter.VERSION,
        "tool": plan["tool"],
        "edition": edition,
        "protocol": plan["protocol"],
        "tool_digest": plan["tool_digest"],
        "plan_digest": plan["plan_digest"],
    }
    calls = []
    started = 0.0
    checked = 0.0

    def check(tx):
        binding, _ = _authority(tx, actor, arguments)
        require(binding == generation, "STALE_VERSION")

    def begin(tx, op):
        check(tx)
        if op == "probe":
            count = sum(c["data"]["provider"] == "mcp" for c in tx.all("_m2_calls"))
            require(count + 2 <= tx.settings.permits["mcp"].max_calls, "BUDGET_EXCEEDED")
        key = ["T18", generation, plan["plan_digest"], op]
        ident = gateway.reserve(tx, "mcp", op, arguments, key)
        tx.private(tx.get("_m2_calls", ident))["meta"].update(
            plan_digest=plan["plan_digest"], tool_digest=plan["tool_digest"], generation=generation
        )
        return ident

    def finish(result):
        entry = calls[-1]
        # The stdio peer issues no provider receipt. Keep an independent result hash.
        reply = gateway.Reply(result, actual_micro_usd=0) if result is not None else None

        def settle(tx):
            state = gateway.settle(tx, entry["id"], reply, time.monotonic() - started)
            if result is not None:
                tx.private(tx.get("_m2_calls", entry["id"]))["meta"]["result_digest"] = digest(result)
            return state

        entry["state"] = k.atomic(settle)

    def authorize(op, actual):
        nonlocal started, checked
        require(
            actual == plan and op == ("probe" if not calls else "call") and len(calls) < 2, "SCOPE_DENIED"
        )
        if op == "call":
            # Discovery already completed, even if the owner withdraws before the next transaction.
            finish(proof)
        ident = k.atomic(lambda tx: begin(tx, op))
        calls.append({"operation": op, "id": ident, "state": "reserved"})
        checked = started = time.monotonic()

    def cancelled():
        nonlocal checked
        if not calls or time.monotonic() - checked < 0.2:
            return False
        checked = time.monotonic()
        try:
            k.atomic(check)
        except DomainError:
            return True
        return False

    try:
        observed = mcp_adapter.read(plan, authorize=authorize, timeout=timeout, cancelled=cancelled)
    except mcp_adapter.MCPError as exc:
        if calls and calls[-1]["state"] == "reserved":
            finish({"sent": False} if calls[-1]["operation"] == "call" and not exc.sent else None)
        result = proof | {"available": False, "reason": exc.code, "calls": calls}
    else:
        require(len(calls) == 2 and calls[1]["operation"] == "call", "SCOPE_DENIED")
        finish(observed)
        result = proof | observed | {"available": True, "reason": None, "calls": calls}

    def record(tx):
        check(tx)
        stages.record(tx, "mcp", result["available"], result)

    k.atomic(record)
    return result
