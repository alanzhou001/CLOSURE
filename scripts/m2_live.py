"""Explicit operator-only drill. No implicit retries, no user project, no credential output."""

import argparse
import hashlib
import json
import os
import time
import uuid
from datetime import timedelta
from pathlib import Path
from xml.etree import ElementTree

from closure import gateway, stages
from closure.client import private_write
from closure.core import DomainError, digest, parse, require, stamp
from closure.service import open_kernel

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / ".evidence"
HOME = OUT / "m2-lab"


def load(name):
    return json.loads((HOME / (name + ".json")).read_text())


def save(name, data):
    private_write(
        HOME / (name + ".json"), json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    )


def preflight():
    suite = ElementTree.parse(OUT / "m2-offline.xml").getroot().find("testsuite")
    require(suite is not None and all(int(suite.get(k)) == 0 for k in ("errors", "failures", "skipped")))
    names = {test.get("classname").split(".")[-1] for test in suite.findall("testcase")}
    require(
        {
            "test_m2_binding",
            "test_m2_gateway",
            "test_m2_integration",
            "test_m2_hosts",
            "test_m2_host_pilot",
            "test_m2_mcp",
            "test_m2_mcp_pilot",
            "test_m2_bridge",
            "test_m2_recovery",
        }
        <= names
    )
    drill = json.loads((OUT / "m2-recovery.json").read_text())
    require(
        set(drill) == {"missing_at_t0", "approved_at_t0"}
        and all(
            v["bad_file_denied"]
            and v["executed_actions"] == v["facts"] == v["simulated_deliveries"] == 1
            and v["outstanding"] == v["fabricated_attempts"] == 0
            for v in drill.values()
        )
    )
    return {
        "tests": int(suite.get("tests")),
        "drill": digest(drill),
        "report": hashlib.sha256((OUT / "m2-offline.xml").read_bytes()).hexdigest(),
    }


def host(k, args):
    from closure.host_pilot import run_host

    require(args.binary and args.sha256 and args.version)
    return run_host(
        k,
        k.owner,
        args.kind,
        args.binary,
        args.sha256,
        args.version,
        "openai" if args.kind == "codex" else "deepseek",
        probe_only=args.action == "version",
        cancel_before_send=args.action == "cancel",
    )


def _dependencies(tx):
    """Pin the exact successful prerequisite generations, not just their labels."""
    require(
        gateway.enabled(tx) and not tx.system["data"]["paused"] and not tx.system["data"]["live_effects"],
        "FEATURE_DISABLED",
    )
    names = ("M2-03a", "T16", "T17", "T18", "codex", "claude")
    for key in names:
        stages.require_passed(tx, key)
    rows = {n: stages.latest(tx, n) for n in names}
    require(rows["T17"]["evidence"] == digest([rows["codex"], rows["claude"]]), "STALE_VERSION")
    require(
        all(parse(rows[n]["at"]) <= parse(rows["T18"]["at"]) for n in ("T16", "T17")), "STALE_VERSION"
    )
    for name in ("T16", "T18"):
        require(rows[name]["evidence"] == digest(load(name)), "EVIDENCE_MISMATCH")
    models = load("T16")
    require(
        all(
            models[n]["available"] and models[n]["model"] == model for n, model in gateway.MODELS.items()
        ),
        "STALE_VERSION",
    )
    require(
        all(
            r and parse(r.expires) > tx.now
            for r in (tx.settings.permits.get(n) for n in (*gateway.MODELS, "codex", "claude", "mcp"))
        ),
        "SCOPE_DENIED",
    )
    return digest(rows)


def _ticket(tx, name):
    return next((r for r in tx.all("_m2_pilots") if r["data"]["name"] == name), None)


def _claim_pilot(tx, args):
    name = args.action
    binding = _dependencies(tx)
    if name == "engineering":
        require(args.kind in ("codex", "claude") and args.binary, "INVALID_INPUT")
        old = load(args.kind)
        require(
            stages.latest(tx, args.kind)["evidence"] == digest(old)
            and old["status"] == "succeeded"
            and old["version"] == args.version
            and old["sha256"] == args.sha256,
            "EVIDENCE_MISMATCH",
        )
    row = _ticket(tx, name)
    if row:
        data = row["data"]
        require(data["binding"] == binding, "STALE_VERSION")
        if data["state"] == "succeeded":
            stages.require_passed(tx, name)
            result = data["result"]
            require(stages.latest(tx, name)["evidence"] == digest(result), "EVIDENCE_MISMATCH")
            if name == "engineering":
                require(result["kind"] == args.kind, "IDEMPOTENCY_CONFLICT")
            return row
        require(data["state"] == "blocked", "EFFECT_UNKNOWN")
    else:
        require(not (stages.latest(tx, name) or {}).get("passed"), "IDEMPOTENCY_CONFLICT")
        row = tx.add("_m2_pilots", {"name": name, "binding": binding})
    tx.touch(row)["data"].update(state="checking", started=stamp(tx.now))
    stages.record(tx, name, False, {"checking": row["id"]})
    stages.record(tx, "T19", False, {"checking": row["id"]})
    return row


def _research(k, args, ticket, evidence):
    from closure import live, mcp_adapter, mcp_pilot, mcp_reader, providers

    from tests.m2_exercise import calculation
    from tests.support import World

    bind = load("bindings")
    provider = "deepseek"
    runtime, agent, project = bind["runtime"], bind["agents"][provider], bind["project"]
    start = time.perf_counter_ns()
    raw = (ROOT / "examples/m1-reproduction/v2.csv").read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    xs = list(map(int, raw.splitlines()[1:]))
    require(sha == mcp_reader.FILES["v2"][1] and xs == providers.SAMPLES["v2"], "EVIDENCE_MISMATCH")
    expected = {"n": len(xs), "sum": sum(xs), "mean": sum(xs) / len(xs)}
    evidence.update(reference=expected, baseline_ns=time.perf_counter_ns() - start, input_sha256=sha)
    fields = {"edition": "v2", "values": xs}

    def check(tx, allow_refresh):
        row = tx.get("_m2_pilots", ticket["id"])
        require(_dependencies(tx) == row["data"]["binding"], "STALE_VERSION")
        rt = tx.get("capabilities", runtime)
        a = tx.get("agents", agent)["data"]
        spec = tx.get("agent_specs", a["current_spec_id"])["data"]["spec"]
        model = tx.get("capabilities", spec["model_id"])
        require(
            a["home_project_id"] == project
            and a["state"] == "ready"
            and tx.scope_active(project)
            and spec["runtime_id"] == runtime
            and not spec["fallback_model_ids"]
            and rt["data"]["enabled"]
            and rt["meta"]["config_ref"] == "gateway.json"
            and model["data"]["enabled"]
            and model["meta"]["config_ref"] == "api." + provider
            and tx.settings.transport is not None,
            "SCOPE_DENIED",
        )
        require(
            not any(
                t["data"]["project_id"] == project
                and t["data"]["state"] not in ("succeeded", "cancelled", "failed")
                for t in tx.all("tasks")
            ),
            "CAPACITY_BUSY",
        )
        prior = [c["data"] for c in tx.all("_m2_calls") if c["data"]["provider"] == provider]
        require(
            not any(c["operation"] == "call" and c["payload_digest"] == digest(fields) for c in prior),
            "IDEMPOTENCY_CONFLICT",
        )
        rule = gateway.policy(tx, provider, "call", fields)
        match = rt["meta"].get("matches", {}).get(model["id"])
        # A selective probe of the other provider can discard the expired match.
        probe = model["data"]["probe"]
        if match:
            expired = parse(match["until"]) <= tx.now
        else:
            expired = probe and parse(probe["probed_at"]) + timedelta(minutes=15) <= tx.now
        if expired:
            require(
                allow_refresh
                and probe
                and probe["available"]
                and probe["runtime_id"] == runtime
                and probe["revision"] == model["data"]["revision"],
                "SCOPE_DENIED",
            )
            for op in ("probe", "tool_probe"):
                gateway.policy(tx, provider, op, fields)
        else:
            live.runtime_check(tx, rt, model["id"])
        needed = 3 if expired else 1
        require(len(prior) + needed <= rule.max_calls, "BUDGET_EXCEEDED")
        gateway.capacity(tx, rule, needed * gateway.REQUEST_CAP)
        return bool(expired)

    # The controller owns this read-only result across restarts. It is verified
    # again before any model operation, including a paid probe.
    mcp = ticket["meta"].get("mcp")
    if not mcp:
        mcp = mcp_pilot.run_reader(k, k.owner, "v2")
    evidence["mcp"] = mcp

    def pin(tx):
        require(
            mcp["available"]
            and mcp["edition"] == "v2"
            and mcp["sha256"] == sha
            and mcp["plan_digest"] == mcp_adapter.prepare("v2")["plan_digest"]
            and all(mcp[key] == value for key, value in expected.items())
            and stages.latest(tx, "mcp")["evidence"] == digest(mcp),
            "EVIDENCE_MISMATCH",
        )
        for op, item in zip(("probe", "call"), mcp["calls"], strict=True):
            call = tx.get("_m2_calls", item["id"])["data"]
            require(
                call["provider"] == "mcp"
                and call["operation"] == op
                and call["state"] == "confirmed"
                and call["payload_digest"] == digest({"edition": "v2"}),
                "EVIDENCE_MISMATCH",
            )
        tx.private(tx.get("_m2_pilots", ticket["id"]))["meta"]["mcp"] = mcp

    k.atomic(pin)
    refresh = k.atomic(lambda tx: check(tx, getattr(args, "refresh", False)))
    evidence["refreshed"] = refresh
    if refresh:
        live.probe(k, k.owner, runtime, only=provider)

    def dispatch(tx):
        check(tx, False)
        tx.touch(tx.get("_m2_pilots", ticket["id"]))["data"]["state"] = "started"

    k.atomic(dispatch)
    w = World(kernel=k, project=project, mission=k.row("projects", project)["data"]["mission_id"])
    evidence.update(calculation(k, w, runtime, agent, "v2", "reproduction"))
    calls = [
        c
        for c in k.rows("_m2_calls")
        if c["meta"].get("run") and digest(c["meta"]["run"]) == evidence["run"]
    ]
    require(len(calls) == 1, "DEPENDENCY_UNAVAILABLE")
    call = calls[0]["data"]
    evidence["usage"] = {
        field: call[field]
        for field in (
            "state",
            "input_tokens",
            "output_tokens",
            "actual_micro_usd",
            "ceiling_micro_usd",
            "elapsed_ms",
        )
    }
    require(
        call["state"] == "confirmed"
        and call["provider"] == provider
        and call["operation"] == "call"
        and call["payload_digest"] == digest(fields)
        and call["input_tokens"]
        and call["output_tokens"]
        and evidence["status"] == "succeeded"
        and evidence["values"] == expected,
        "EVIDENCE_MISMATCH",
    )


def _engineering(k, args, ticket, evidence):
    from closure.host_pilot import SOURCE, _verify

    start = time.perf_counter_ns()
    reference = _verify({"mean.py": SOURCE.replace(" // ", " / ")})
    evidence.update(reference=reference, baseline_ns=time.perf_counter_ns() - start)

    def dispatch(tx):
        require(_dependencies(tx) == ticket["data"]["binding"], "STALE_VERSION")
        provider = "openai" if args.kind == "codex" else "deepseek"
        gateway.capacity(tx, gateway.policy(tx, provider, "host", {"patch": "mean.py"}))
        tx.touch(tx.get("_m2_pilots", ticket["id"]))["data"]["state"] = "started"

    k.atomic(dispatch)
    evidence.update(host(k, args))
    require(
        evidence["status"] == "succeeded"
        and evidence["test_log"] == reference
        and evidence["repository_write"] is False
        and evidence["bridge"]["completed"]
        and [u["operation"] for u in evidence["usage"]] == ["probe", "call", "host"]
        and all(u["state"] == "confirmed" for u in evidence["usage"]),
        "DEPENDENCY_UNAVAILABLE",
    )


def _pilot(k, args):
    name = args.action
    ticket = None
    evidence = {}
    try:
        drill = preflight()
        ticket = k.atomic(lambda tx: _claim_pilot(tx, args))
        if ticket["data"]["state"] == "succeeded":
            return ticket["data"]["result"]
        (_research if name == "research" else _engineering)(k, args, ticket, evidence)

        def complete(tx):
            binding = _dependencies(tx)
            row = tx.get("_m2_pilots", ticket["id"])
            require(
                row["data"]["state"] == "started" and row["data"]["binding"] == binding, "STALE_VERSION"
            )
            tx.touch(row)["data"].update(state="succeeded", result=evidence)
            stages.record(tx, name, True, evidence)
            pair = []
            for n in ("research", "engineering"):
                sibling = _ticket(tx, n)
                if not sibling or sibling["data"]["state"] != "succeeded":
                    return None
                stages.require_passed(tx, n)
                stage = stages.latest(tx, n)
                require(
                    sibling["data"]["binding"] == binding
                    and stage["evidence"] == digest(sibling["data"]["result"]),
                    "STALE_VERSION",
                )
                pair.append(stage)
            report = {"pilots": pair, "recovery": drill, "dependencies": binding}
            stages.record(tx, "T19", True, report)
            return report

        save(name, evidence)
        combined = k.atomic(complete)
        if combined:
            save("T19", combined)
        return evidence
    except Exception as exc:  # noqa: BLE001 - Never expose private transport or local path details.
        code = exc.code if isinstance(exc, DomainError) else "DEPENDENCY_UNAVAILABLE"
        error = {
            "operation": name,
            "at": stamp(),
            "status": "failed",
            "reason": code,
            "evidence": evidence,
        }

        def reject(tx):
            active = _ticket(tx, name)
            if ticket and active and active["data"]["state"] in ("checking", "started"):
                current = active["data"]["state"]
                tx.touch(active)["data"]["state"] = "blocked" if current == "checking" else "unknown"
                stages.record(tx, name, False, error)
            if not active or active["data"]["state"] != "checking":
                stages.record(tx, "T19", False, error)

        k.atomic(reject)
        save("attempt-" + uuid.uuid4().hex, error)
        raise DomainError(code) from None


def run(k, args):
    action = args.action

    def store(name, result, ok):
        save(name, result)
        k.atomic(lambda tx: stages.record(tx, name, ok, result))
        return result

    def passed(*names):
        for name in names:
            k.atomic(lambda tx, name=name: stages.require_passed(tx, name))

    if action in ("research", "engineering"):
        return _pilot(k, args)
    if action == "preflight":
        return store("M2-03a", preflight(), True)
    passed("M2-03a")
    if action == "catalog":
        fields = {"edition": "v1"}
        return gateway.perform(
            k,
            "openai",
            "probe",
            fields,
            "catalog",
            lambda rule: k.settings.transport(rule, "probe", fields),
        )
    if action == "replace-model":
        from closure import live

        from tests.m2_exercise import calculation
        from tests.support import World

        bind = load("bindings")
        result = load("T16")
        provider = "openai"
        require(
            not result[provider]["available"] and result[provider]["model"] != gateway.MODELS[provider]
        )
        w = World(
            kernel=k,
            project=bind["project"],
            mission=k.row("projects", bind["project"])["data"]["mission_id"],
        )
        runtime = bind["runtime"]
        mid = next(
            m["id"] for m in k.rows("capabilities") if m["meta"].get("config_ref") == "api." + provider
        )
        base = k.rows("agent_specs")[0]["data"]["spec"]
        live.probe(k, k.owner, runtime, only=provider)
        info = k.row("capabilities", runtime)["meta"]["matches"][mid]
        updated = {key: info[key] for key in ("model", "available", "reason", "tool_calls")}
        if updated["available"]:
            bind["agents"][provider] = live.agent(k.command, w.project, base, runtime, [mid], provider)
            save("bindings", bind)
            updated["calculation"] = calculation(k, w, runtime, bind["agents"][provider], "v1", provider)
        result[provider] = updated
        ok = all(
            o["available"]
            and o["calculation"]["status"] == "succeeded"
            and o["calculation"]["values"] == {"n": 4, "sum": 20, "mean": 5}
            for o in result.values()
        )
        used = {
            c["data"]["provider"]
            for c in k.rows("_m2_calls")
            if c["data"]["operation"] == "call"
            and c["data"]["state"] == "confirmed"
            and c["data"]["input_tokens"]
            and c["data"]["output_tokens"]
        }
        return store("T16", result, ok and used == set(gateway.MODELS))
    if action == "models":
        from tests.m2_exercise import model_check

        require(not k.rows("projects"), "IDEMPOTENCY_CONFLICT")
        result, bindings = model_check(k)
        save("bindings", bindings)
        ok = all(
            m["available"]
            and m["calculation"]["status"] == "succeeded"
            and m["calculation"]["values"] == {"n": 4, "sum": 20, "mean": 5}
            for m in result.values()
        )
        calls = [c["data"] for c in k.rows("_m2_calls") if c["data"]["operation"] == "call"]
        ok = ok and len(calls) == 2 and all(c["input_tokens"] and c["output_tokens"] for c in calls)
        return store("T16", result, ok)
    if action == "version":
        return host(k, args)
    if action in {"confirm-exit", "confirm-metered-exit"}:
        from closure.host_pilot import confirm_local_exit

        report = load(("cancel-" if action == "confirm-exit" else "") + args.kind)
        return k.atomic(lambda tx: confirm_local_exit(tx, report))
    if action == "cancel":
        r = host(k, args)
        save("cancel-" + args.kind, r)
        return r
    if action == "host":
        stop = load("cancel-" + args.kind)
        require(
            stop.get("cancel_requested")
            and stop["status"] == "cancelled"
            and stop["resume"]["calls"] == 0
            and stop["sha256"] == args.sha256
            and stop["version"] == args.version,
            "FEATURE_DISABLED",
        )
        r = host(k, args)
        store(args.kind, r, r["status"] == "succeeded")
        pair = [k.atomic(lambda tx, n=n: stages.latest(tx, n)) for n in ("codex", "claude")]
        if all(pair):
            store(
                "T17",
                pair,
                all(i["passed"] and i["policy"] == k.atomic(stages.fingerprint) for i in pair),
            )
        return r
    passed("T16", "T17")
    if action == "read":
        from closure.mcp_pilot import run_reader

        r = run_reader(k, k.owner, "v1")
        return store("T18", r, r["available"] and (r["n"], r["sum"], r["mean"]) == (4, 20, 5))
    raise DomainError("INVALID_INPUT")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action",
        choices=[
            "preflight",
            "catalog",
            "replace-model",
            "models",
            "version",
            "cancel",
            "confirm-exit",
            "confirm-metered-exit",
            "host",
            "read",
            "research",
            "engineering",
        ],
    )
    parser.add_argument("--kind", choices=["codex", "claude"])
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--sha256")
    parser.add_argument("--version")
    parser.add_argument(
        "--refresh", action="store_true", help="Refresh an expired research model probe only."
    )
    args = parser.parse_args()
    if args.refresh and args.action != "research":
        parser.error("--refresh is only available for research")
    require(os.environ.get("CLOSURE_M2_DRILL") == "authorized" and __debug__, "SCOPE_DENIED")
    policy = OUT / "m2-policy.json"
    gateway.load_policy(policy)
    HOME.mkdir(mode=0o700, exist_ok=True)
    if not (HOME / "schema.json").exists():
        require(args.action == "preflight")
        save("schema", "m2_" + uuid.uuid4().hex)
    os.environ.update(
        CLOSURE_SCHEMA=load("schema"),
        CLOSURE_HOME=str(HOME),
        CLOSURE_M2_POLICY=str(policy),
        CLOSURE_URL=os.environ["CLOSURE_TEST_URL"],
    )
    k = open_kernel()
    try:
        try:
            result = run(k, args)
        except DomainError as exc:
            if args.action in ("research", "engineering"):
                print(json.dumps({"operation": args.action, "status": "failed", "reason": exc.code}))
                raise SystemExit(1) from None
            raise
        save("attempt-" + uuid.uuid4().hex, {"at": stamp(), "operation": args.action, "result": result})
        print(json.dumps(result, ensure_ascii=False))
        if args.action in ("models", "replace-model", "read"):
            key = "T18" if args.action == "read" else "T16"
            if not k.atomic(lambda tx: stages.latest(tx, key))["passed"]:
                raise SystemExit(1)
        if (
            args.action in ("host", "version", "cancel")
            and result.get("status")
            != {"host": "succeeded", "version": "available", "cancel": "cancelled"}[args.action]
        ):
            raise SystemExit(1)
    finally:
        save("usage", [r["data"] for r in k.rows("_m2_calls")])
        save("stages", [r["data"] for r in k.rows("_m2_stages")])
        k.engine.dispose()


if __name__ == "__main__":
    main()
