"""Trusted M2 admission. No provider SDK or user-supplied URL crosses this boundary."""

from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .core import digest, fail, parse, require, stamp

MODELS = {"deepseek": "deepseek-flash", "openai": "gpt-5.4-nano-2026-03-17"}
REGISTRY = {"model": {"api." + name for name in MODELS}, "runtime": {"gateway.json"}, "tool": {"mcp.csv"}}
# Micro-USD. A request is price-bounded before the first byte is sent.
REQUEST_CAP = 5000
MAX_TOTAL = 100000


class Permit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)
    provider: Literal["deepseek", "openai", "codex", "claude", "mcp"]
    account: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,30}$")
    purpose: Literal["public_csv", "isolated_diff", "csv_read"]
    fields: list[Literal["edition", "values", "patch", "model", "test", "version"]]
    operations: list[Literal["probe", "tool_probe", "call", "resume", "host"]]
    expires: str
    max_calls: int = Field(ge=0, le=8)
    max_seconds: int = Field(ge=1, le=120)
    max_micro_usd: int = Field(ge=0, le=MAX_TOTAL)
    credential_env: Literal["DEEPSEEK_API_KEY", "OPENAI_API_KEY"] | None = None

    @field_validator("expires")
    @classmethod
    def time_bound(cls, value):
        if parse(value).tzinfo is None:
            raise ValueError("UTC expiry required")
        return value


@dataclass(frozen=True)
class Reply:
    result: dict
    input_tokens: int | None = None
    output_tokens: int | None = None
    actual_micro_usd: int | None = None
    receipt: str | None = None


def load_policy(path):
    path = Path(path)
    require(
        not path.is_symlink()
        and path.is_file()
        and path.stat().st_uid == os.getuid()
        and path.stat().st_mode & 0o077 == 0,
        "SCOPE_DENIED",
    )
    data = json.loads(path.read_text())
    items = [Permit.model_validate(p) for p in data]
    rules = {p.provider: p for p in items}
    require(len(items) == len(rules) and sum(p.max_micro_usd for p in items) <= MAX_TOTAL)
    return rules


def activate(tx):
    require(
        tx.actor["role"] == "K" and tx.settings.permits and not tx.system["meta"].get("recovery_id"),
        "SCOPE_DENIED",
    )
    if tx.system["data"]["phase"] not in ("M2", "M3"):
        tx.touch(tx.system)["data"]["phase"] = "M2"
    # Real external writes are not part of this release.
    require(not tx.system["data"]["live_effects"], "FEATURE_DISABLED")


def enabled(tx):
    return (
        tx.system["data"]["phase"] in ("M2", "M3")
        and bool(tx.settings.permits)
        and not tx.system["meta"].get("recovery_id")
    )


def policy(tx, provider, op, payload):
    rule = tx.settings.permits.get(provider)
    require(enabled(tx) and rule and rule.provider == provider, "FEATURE_DISABLED")
    require(not tx.system["data"]["paused"], "PAUSED")
    require(op in rule.operations and parse(rule.expires) > tx.now, "SCOPE_DENIED")
    tx.guard(lambda: require(parse(rule.expires) > tx.now, "SCOPE_DENIED"))
    require(isinstance(payload, dict) and set(payload) <= set(rule.fields), "SCOPE_DENIED")
    if provider in MODELS:
        from .providers import Transport

        if isinstance(tx.settings.transport, Transport):
            from .stages import require_passed

            require_passed(tx, "M2-03a")
        require(
            rule.credential_env == provider.upper() + "_API_KEY" and rule.purpose == "public_csv",
            "SCOPE_DENIED",
        )
        if op == "host":
            require(payload == {"patch": "mean.py"}, "SCOPE_DENIED")
            return rule
        require(
            payload.get("edition") in ("v1", "v2") and set(payload) <= {"edition", "values"},
            "SCOPE_DENIED",
        )
        values = payload.get("values", [])
        require(
            isinstance(values, list)
            and len(values) <= 16
            and all(type(n) is int and abs(n) < 1000 for n in values),
            "SCOPE_DENIED",
        )
    elif provider == "mcp":
        require(
            rule.purpose == "csv_read" and payload in ({"edition": "v1"}, {"edition": "v2"}),
            "SCOPE_DENIED",
        )
    else:
        require(rule.purpose == "isolated_diff", "SCOPE_DENIED")
    return rule


def capacity(tx, rule, ceiling=REQUEST_CAP, *, op="call"):
    ledger = [r["data"] for r in tx.all("_m2_calls")]
    prior = [r for r in ledger if r["provider"] == rule.provider]
    require(all(r["state"] == "confirmed" for r in prior), "EFFECT_UNKNOWN")
    require(
        # Local signed-binary help has no network and records observed_calls=0.
        # Rate-limit those separately. Every provider request, even discovery, shares its cap.
        (
            sum((entry["operation"] == "probe") == (op == "probe") for entry in prior)
            if rule.provider in {"claude", "codex"}
            else len(prior)
        )
        < rule.max_calls
        and sum(r["ceiling_micro_usd"] for r in prior) + ceiling <= rule.max_micro_usd
        and sum(r["ceiling_micro_usd"] for r in ledger) + ceiling <= MAX_TOTAL,
        "BUDGET_EXCEEDED",
    )


def reserve(tx, provider, op, payload, key, *, cost=None):
    require(tx.actor["role"] == "K", "SCOPE_DENIED")
    rule = policy(tx, provider, op, payload)
    ceiling = REQUEST_CAP if provider in MODELS else 0
    if cost is not None:
        require(type(cost) is int and cost >= ceiling, "BUDGET_EXCEEDED")
        ceiling = cost
    return meter(
        tx,
        provider,
        op,
        payload,
        key,
        ceiling,
        rule.account,
        rule.purpose,
        digest(rule.model_dump()),
        rule.max_seconds,
        lambda: capacity(tx, rule, ceiling, op=op),
    )


def meter(
    tx, provider, op, payload, key, ceiling, account, purpose, policy_hash, timeout, admission, **scope
):
    """Commit the shared call ledger only after the caller's scoped admission checks."""
    require(tx.actor["role"] == "K", "SCOPE_DENIED")
    ledger = [r["data"] for r in tx.all("_m2_calls")]
    require(key and not any(r["key"] == digest(key) for r in ledger), "IDEMPOTENCY_CONFLICT")
    admission()
    return tx.add(
        "_m2_calls",
        dict(
            key=digest(key),
            provider=provider,
            account=account,
            operation=op,
            purpose=purpose,
            fields=sorted(payload),
            payload_digest=digest(payload),
            policy=policy_hash,
            started=stamp(tx.now),
            deadline_seconds=timeout,
            **scope,
            state="reserved",
            ceiling_micro_usd=ceiling,
            actual_micro_usd=None,
            input_tokens=None,
            output_tokens=None,
            receipt=None,
        ),
    )["id"]


def settle(tx, ident, reply, elapsed):
    require(tx.actor["role"] == "K", "SCOPE_DENIED")
    row = tx.get("_m2_calls", ident)
    data = row["data"]
    require(data["state"] == "reserved", "IDEMPOTENCY_CONFLICT")
    tx.touch(row)
    data.update(ended=stamp(tx.now), elapsed_ms=math.ceil(elapsed * 1000), state="unknown")
    if reply is not None:
        for value in (reply.input_tokens, reply.output_tokens, reply.actual_micro_usd):
            require(value is None or type(value) is int and value >= 0)
        data.update(
            state="confirmed",
            input_tokens=reply.input_tokens,
            output_tokens=reply.output_tokens,
            actual_micro_usd=reply.actual_micro_usd,
            receipt=digest(reply.receipt) if reply.receipt else None,
        )
        if reply.actual_micro_usd is not None and reply.actual_micro_usd > data["ceiling_micro_usd"]:
            data["state"] = "overrun"
    return data["state"]


def perform(kernel, provider, op, payload, key, send, *, before=None, after=None):
    """Reserve under lock, use one transport attempt, and never infer zero from silence."""

    def begin(tx):
        ident = reserve(tx, provider, op, payload, key)
        if before:
            before(tx, ident)
        return ident, tx.settings.permits[provider]

    ident, rule = kernel.atomic(begin)
    start = time.monotonic()
    reply = None
    try:
        result = send(rule)
        if isinstance(result, Reply):
            reply = result
    except Exception:
        # Provider error bodies can include the prompt or credentials.
        pass
    elapsed = time.monotonic() - start

    def finish(tx):
        state = settle(tx, ident, reply, elapsed)
        if after:
            after(tx, ident, reply)
        return state

    state = kernel.atomic(finish)
    if state != "confirmed" or elapsed > rule.max_seconds:
        fail("DEPENDENCY_UNAVAILABLE")
    return reply.result
