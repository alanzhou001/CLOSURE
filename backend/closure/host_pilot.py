"""A fixed, metered public engineering exercise. No user code or repository paths are accepted."""

from __future__ import annotations

import ast
import hashlib
import operator
import re
import threading
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path

from . import gateway, stages
from .core import OWNER, DomainError, digest, parse, require, uid
from .host_bridge import HostBridge
from .hosts import HostAdapter, HostConfig, HostJob, HostResult, apply_patch
from .kernel import current
from .providers import PATCH_PROMPT, SOURCE

_PAIRS = {"codex": "openai", "claude": "deepseek"}
_INPUT = {"mean.py": SOURCE}
_UPSTREAM = {"patch": "mean.py"}
_PROMPT_HASH = hashlib.sha256(PATCH_PROMPT.encode()).hexdigest()
_SUITE = "mean.fractional.v1"
_CASES = (((1, 2), 1.5), ((-2, 1), -0.5), ((2, 4, 6, 8), 5.0), ((2, 4, 6, 12), 6.0), ((0,), 0.0))
_USAGE = (
    "provider",
    "operation",
    "state",
    "started",
    "ended",
    "elapsed_ms",
    "input_tokens",
    "output_tokens",
    "ceiling_micro_usd",
    "actual_micro_usd",
    "observed_calls",
    "observed_seconds",
)


def _evaluate(source):
    # This tiny interpreter admits exactly the two expression trees under test.
    # Never exec, import, install or run a model-generated program or test.
    tree = ast.parse(source)
    if ast.dump(tree) == ast.dump(ast.parse(SOURCE)):
        divide = operator.floordiv
    elif ast.dump(tree) == ast.dump(ast.parse(SOURCE.replace(" // ", " / "))):
        divide = operator.truediv
    else:
        raise ValueError("unexpected syntax")
    return [divide(sum(xs), len(xs)) for xs, _ in _CASES]


def _verify(files):
    text = files["mean.py"]
    if set(files) != {"mean.py"} or not re.fullmatch(
        r"def mean\(xs\): *return sum\(xs\) */ *len\(xs\)\n", text
    ):
        raise ValueError("unapproved source")
    expected = [value for _, value in _CASES]
    baseline = _evaluate(SOURCE)
    if baseline == expected or _evaluate(text) != expected:
        raise ValueError("failed regression")
    failures = sum(a != b for a, b in zip(baseline, expected, strict=True))
    return f"{_SUITE} | restricted AST | baseline {failures} failed | corrected {len(expected)} passed\n"


def _summary(row: HostResult):
    return {
        k: getattr(row, k)
        for k in ("status", "reason", "version", "calls", "seconds", "elapsed_ms", "resumable")
    }


def run_host(
    k, actor, kind, executable, sha256, version, provider, *, probe_only=False, cancel_before_send=False
):
    """Run one authorized CLI in isolation. Return only public, JSON-compatible evidence.

    Credentials stay inside k.settings.transport. The caller, not this exercise,
    decides whether the evidence is sufficient to record a passed stage.
    """
    report = {"status": "unavailable", "reason": "invalid_config", "usage": []}
    if (
        not isinstance(kind, str)
        or _PAIRS.get(kind) != provider
        or kind not in _PAIRS
        or type(probe_only) is not bool
        or type(cancel_before_send) is not bool
        or (cancel_before_send and probe_only)
        or not isinstance(sha256, str)
        or not re.fullmatch("[0-9a-f]{64}", sha256)
        or not isinstance(version, str)
        or not re.fullmatch(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}(?:[-+][A-Za-z0-9.-]{1,32})?", version)
    ):
        return report
    model = gateway.MODELS[provider]
    # The Claude CLI receives a protocol routing alias, never an Anthropic account.
    alias = model if kind == "codex" else "claude-sonnet-4-6"
    report.update(kind=kind, provider=provider, model=model, cli_model=alias, sha256=sha256, version="")
    probe_payload = {"version": version, "model": alias}
    call_payload = {**probe_payload, "patch": "mean.py", "test": _SUITE}
    generation = uid()
    ledger = {}
    transport = k.settings.transport
    snapshot = None
    allowed = threading.Event()
    bridge = None
    emitted = []

    def guard(tx):
        nonlocal snapshot
        prior = tx.actor
        tx.actor = actor
        try:
            require(actor["role"] == "O" and actor["id"] == OWNER, "SCOPE_DENIED")
            current(tx)
        finally:
            tx.actor = prior
        stages.require_passed(tx, "M2-03a")
        require(not tx.system["data"]["live_effects"], "FEATURE_DISABLED")
        host = gateway.policy(tx, kind, "probe", probe_payload)
        require(host.max_seconds >= 10 and host.credential_env is None, "SCOPE_DENIED")
        if not probe_only:
            gateway.policy(tx, kind, "call", call_payload)
            gateway.policy(tx, provider, "host", _UPSTREAM)
            require(transport is not None and transport is tx.settings.transport, "SCOPE_DENIED")
        epoch = digest(
            [
                tx.system["meta"]["instance_epoch"],
                tx.system["meta"]["policy_version"],
                tx.system["meta"]["auth_epoch"],
                tx.system["data"]["execution_epoch"],
                stages.fingerprint(tx),
                stages.latest(tx, "M2-03a")["seq"],
            ]
        )
        if snapshot is None:
            snapshot = epoch
        require(snapshot == epoch, "STALE_VERSION")
        return host

    def before(op):
        def reserve(tx, ident):
            guard(tx)
            if op == "host":
                require(
                    allowed.is_set()
                    and tx.get("_m2_calls", ledger["call"])["data"]["state"] == "reserved",
                    "SCOPE_DENIED",
                )
            ledger[op] = ident
            tx.get("_m2_calls", ident)["data"]["pilot_digest"] = digest(
                [generation, kind, provider, sha256, version, _PROMPT_HASH, _INPUT, _SUITE, snapshot]
            )

        return reserve

    def upstream(prompt):
        require(allowed.is_set() and prompt == PATCH_PROMPT, "SCOPE_DENIED")
        if cancel_before_send:
            report["cancel_requested"] = adapter.cancel()
            threading.Event().wait(
                0.35
            )  # Give the adapter time to observe process exit before HTTP failure.
            require(False, "SCOPE_DENIED")

        def send(rule):
            require(allowed.is_set(), "SCOPE_DENIED")
            return transport(rule, "host", dict(_UPSTREAM))

        response = gateway.perform(
            k, provider, "host", _UPSTREAM, [generation, "host"], send, before=before("host")
        )
        require(
            response.get("available") is True and response.get("model") == model, "DEPENDENCY_UNAVAILABLE"
        )
        text = response["diff"]
        if not text.endswith("\n"):
            text += "\n"
        apply_patch(_INPUT, text)
        emitted.append(text)
        return text

    def authorize(op, manifest):
        require(op in ("probe", "call") and op in ledger, "SCOPE_DENIED")

        def check(tx):
            rule = guard(tx)
            data = tx.get("_m2_calls", ledger[op])["data"]
            require(
                data["provider"] == kind and data["operation"] == op and data["state"] == "reserved",
                "SCOPE_DENIED",
            )
            expected = {
                "kind": kind,
                "model": alias,
                "account": rule.account,
                "revision": 1,
                "version": version,
                "sha256": sha256,
                "provider": "gateway",
                "endpoint_port": None,
                "calls": 0,
                "seconds": 10,
            }
            if op == "call":
                expected.update(
                    endpoint_port=bridge.port,
                    calls=1,
                    seconds=job.timeout_seconds,
                    grant=job.grant,
                    policy=job.policy,
                    inputs=job.inputs,
                    files_sha256=digest(_INPUT),
                    prompt_sha256=_PROMPT_HASH,
                )
            require(manifest == expected, "SCOPE_DENIED")

        k.atomic(check, actor)
        if op == "call":
            allowed.set()

    def run(adapter, op, payload):
        observed = None

        def launch(_):
            nonlocal observed
            try:
                observed = adapter.probe() if op == "probe" else adapter.execute(job)
            finally:
                allowed.clear()
            if observed.status == "unknown":
                return None
            return gateway.Reply(_summary(observed))

        def settle(tx, ident, _reply):
            if observed:
                data = tx.get("_m2_calls", ident)["data"]
                data.update(observed_calls=observed.calls, observed_seconds=observed.seconds)

        try:
            gateway.perform(
                k, kind, op, payload, [generation, op], launch, before=before(op), after=settle
            )
        finally:
            if observed:
                report["probe" if op == "probe" else "execution"] = _summary(observed)
                report["version"] = observed.version
        return observed

    try:
        rule = k.atomic(guard, actor)
        job = HostJob(
            PATCH_PROMPT,
            dict(_INPUT),
            digest(rule.model_dump()),
            snapshot,
            digest([_INPUT, _PROMPT_HASH, _SUITE]),
            timeout_seconds=rule.max_seconds - 1,
        )
        config = HostConfig(kind, Path(executable), sha256, version, alias, rule.account, 1)

        def active():
            return (
                k.settings.permits.get(kind) == rule
                and parse(rule.expires) > k.settings.clock()
                and (probe_only or k.settings.transport is transport)
            )

        context = (
            nullcontext()
            if probe_only
            else HostBridge(kind, PATCH_PROMPT, upstream, model=alias, upstream_model=model)
        )
        with context as bridge:
            if bridge:
                config = replace(
                    config,
                    endpoint_port=bridge.port,
                    endpoint_nonce=bridge.nonce,
                    bridge_token=bridge.token,
                )
            with HostAdapter(config, authorize, verify=_verify, active=active) as adapter:
                probed = run(adapter, "probe", probe_payload)
                if probed.status != "available" or probe_only:
                    report.update(status=probed.status, reason=probed.reason)
                    return report
                result = run(adapter, "call", call_payload)
                if cancel_before_send:
                    report.update(status=result.status, reason=result.reason)
                    if result.status == "cancelled":
                        report["resume"] = _summary(adapter.execute(job, resume=True))
                    return report
                if result.status != "succeeded":
                    report.update(status=result.status, reason=result.reason)
                    return report
        k.atomic(guard, actor)
        require(bridge.report()["completed"] and emitted == [result.diff], "DEPENDENCY_UNAVAILABLE")
        require(
            re.fullmatch(
                r"--- a/mean\.py\n\+\+\+ b/mean\.py\n@@ -1(?:,1)? \+1(?:,1)? @@\n"
                r"-" + re.escape(SOURCE) + r"\+[^\n]+\n",
                result.diff,
            ),
            "DEPENDENCY_UNAVAILABLE",
        )
        updated = apply_patch(_INPUT, result.diff)
        require(_verify(updated) == result.test_log and not result.resumable, "DEPENDENCY_UNAVAILABLE")
        report.update(
            status="succeeded",
            reason="verified",
            diff=result.diff,
            test_log=result.test_log,
            input_digest=digest(_INPUT),
            output_digest=digest(updated),
            prompt_sha256=_PROMPT_HASH,
            diff_sha256=hashlib.sha256(result.diff.encode()).hexdigest(),
            isolation="read_only_copy",
            repository_write=False,
        )
    except DomainError as exc:
        event = report.get("execution", {})
        if event.get("status") == "unknown":
            report.update(status="unknown", reason=event["reason"])
        else:
            report.update(status="unavailable", reason=exc.code)
    except Exception:  # noqa: BLE001 - Hide transport, credential and local-path errors.
        report.update(status="unknown" if ledger else "unavailable", reason="pilot_failed")
    finally:
        allowed.clear()
        if bridge:
            report["bridge"] = bridge.report()
        for ident in list(ledger.values()):
            try:
                data = k.row("_m2_calls", ident)["data"]
            except Exception:  # noqa: BLE001 - Evidence is incomplete after any ledger read error.
                report.update(status="unknown", reason="ledger_unavailable")
                report.pop("diff", None)
                report.pop("test_log", None)
                continue
            report["usage"].append({"id": ident, **{key: data[key] for key in _USAGE if key in data}})
    return report


def confirm_local_exit(tx, report):
    """Trusted control plane only. Resolve a reaped CLI failure. Upstream usage always remains separately metered."""
    require(tx.actor["role"] == "K", "SCOPE_DENIED")
    kind = report["kind"]
    require(
        kind in _PAIRS
        and report["provider"] == _PAIRS[kind]
        and report["status"] == "unknown"
        and re.fullmatch(r"host_exit_[1-9][0-9]*", report["reason"]),
        "EFFECT_UNKNOWN",
    )
    stages.require_passed(tx, "M2-03a")
    bridge = report["bridge"]
    require(
        bridge["host"] == kind
        and bridge["source"] == "local_protocol_bridge"
        and type(bridge["accepted"]) is bool
        and bridge["completed"] is False
        and report["probe"]["status"] == "available"
        and report["execution"]["reason"] == report["reason"],
        "EFFECT_UNKNOWN",
    )
    entries = report["usage"]
    sent = bridge["accepted"]
    require(
        [r["operation"] for r in entries] == (["probe", "call", "host"] if sent else ["probe", "call"]),
        "EFFECT_UNKNOWN",
    )
    rows = [tx.get("_m2_calls", r["id"]) for r in entries]
    data = rows[1]["data"]
    group = data["pilot_digest"]
    if sent:
        upstream = rows[2]["data"]
        require(
            bridge["error"] in {"gateway_failed", "invalid_patch"}
            and upstream["state"] == "confirmed"
            and upstream["receipt"]
            and upstream["input_tokens"]
            and upstream["output_tokens"]
            and upstream["provider"] == _PAIRS[kind]
            and upstream["operation"] == "host",
            "EFFECT_UNKNOWN",
        )
        require(stages.latest(tx, kind)["evidence"] == digest(report), "EVIDENCE_MISMATCH")
    require(
        {r["id"] for r in tx.all("_m2_calls") if r["data"].get("pilot_digest") == group}
        == {r["id"] for r in rows},
        "EFFECT_UNKNOWN",
    )
    for entry, row in zip(entries, rows, strict=True):
        fields = row["data"]
        require(
            fields["provider"] == (_PAIRS[kind] if row == rows[-1] and sent else kind)
            and fields["account"] == tx.settings.permits[fields["provider"]].account
            and fields["policy"] == digest(tx.settings.permits[fields["provider"]].model_dump())
            and entry == {"id": row["id"], **{key: fields[key] for key in _USAGE if key in fields}},
            "EFFECT_UNKNOWN",
        )
    require(
        data["state"] == "unknown" and data["observed_calls"] == 1 and data["ceiling_micro_usd"] == 0,
        "EFFECT_UNKNOWN",
    )
    tx.touch(rows[1])["data"].update(
        state="confirmed",
        resolution="failed_after_metered_response" if sent else "local_exit_before_bridge",
        previous_state="unknown",
        receipt=digest(report),
    )
    return {"resolution": data["resolution"], "observed_calls": 1, "model_requests": int(sent)}
