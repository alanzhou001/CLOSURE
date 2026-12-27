"""Private evidence summaries. Never accept pass flags from public API clients."""

from .core import digest, parse, require, stamp

NAMES = ("openai", "deepseek", "codex", "claude", "mcp", "research", "engineering")


def fingerprint(tx):
    return digest({k: v.model_dump() for k, v in tx.settings.permits.items()})


def latest(tx, stage):
    rows = [row["data"] for row in tx.all("_m2_stages") if row["data"]["stage"] == stage]
    return max(rows, key=lambda row: row["seq"], default=None)


def record(tx, stage, passed, evidence):
    require(
        tx.actor["role"] == "K" and stage in {*NAMES, "M2-03a", "T16", "T17", "T18", "T19"},
        "SCOPE_DENIED",
    )
    old = latest(tx, stage)
    return tx.add(
        "_m2_stages",
        dict(
            stage=stage,
            passed=bool(passed),
            policy=fingerprint(tx),
            evidence=digest(evidence),
            seq=(old["seq"] if old else 0) + 1,
            at=stamp(tx.now),
        ),
    )["id"]


def require_passed(tx, stage):
    row = latest(tx, stage)
    require(row and row["passed"] and row["policy"] == fingerprint(tx), "FEATURE_DISABLED")


def status(tx):
    from .gateway import enabled, MODELS, capacity, REQUEST_CAP
    from .core import DomainError

    states = dict.fromkeys(NAMES, "unavailable")
    for name in NAMES:
        rule = tx.settings.permits.get(name)
        if not enabled(tx) or tx.system["data"]["paused"]:
            continue
        if name not in ("research", "engineering") and (
            not rule or not rule.max_calls or parse(rule.expires) <= tx.now
        ):
            continue
        calls = [r["data"] for r in tx.all("_m2_calls") if r["data"]["provider"] == name]
        if any(c["state"] != "confirmed" for c in calls):
            states[name] = "blocked"
            continue
        if rule:
            try:
                capacity(tx, rule, REQUEST_CAP if name in MODELS else 0)
            except DomainError:
                states[name] = "blocked"
                continue
        if name in MODELS:
            if tx.settings.transport is None:
                continue
            for row in tx.all("capabilities"):
                d = row["data"]
                if (
                    row["meta"].get("config_ref") == "api." + name
                    and d["enabled"]
                    and d["probe"]
                    and d["probe"]["available"]
                ):
                    runtime = tx.get("capabilities", d["probe"]["runtime_id"])
                    probe = runtime["meta"].get("matches", {}).get(row["id"], {})
                    if (
                        runtime["data"]["enabled"]
                        and probe.get("available")
                        and parse(probe["until"]) > tx.now
                        and probe["revision"] == d["revision"]
                        and probe["runtime_revision"] == runtime["data"]["revision"]
                        and probe["policy"] == digest(rule.model_dump())
                    ):
                        states[name] = "available"
        else:
            item = latest(tx, name)
            if item and item["passed"] and item["policy"] == fingerprint(tx):
                states[name] = "passed" if name in ("research", "engineering") else "available"
    return states


def alerts(tx):
    if tx.system["data"]["phase"] not in ("M2", "M3"):
        return []
    return [f"M2|{kind}|{value}" for kind, value in status(tx).items()]
