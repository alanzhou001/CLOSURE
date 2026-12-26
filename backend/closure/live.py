"""M2 composition, opt-in runtime probes and trusted metering for public CSV workloads."""

from datetime import timedelta
import json
from . import budget, gateway
from .core import DomainError, digest, parse, require, stamp, uid
from .providers import SAMPLES


def agent(submit, project, base, runtime, models, name):
    spec = base | dict(
        name=name,
        runtime_id=runtime,
        model_id=models[0],
        fallback_model_ids=models[1:],
        limits=base["limits"] | {"can_spawn": False, "max_children": 0, "max_depth": 0},
    )
    row = submit("agent.create", dict(project_id=project, spec=spec, allocations=[]))["resource"]
    grants = [
        (runtime, ["runtime.execute"]),
        (spec["policy_id"], ["context.read", "artifact.read", "artifact.upload", "knowledge.read"]),
    ]
    grants.extend((model, ["model.invoke"]) for model in models)
    for capability, actions in grants:
        submit(
            "grant.configure",
            dict(
                action="grant",
                principal_id=row["id"],
                grant_id=None,
                expires_at=None,
                scope=dict(kind="project", id=project),
                capability_id=capability,
                actions=actions,
            ),
        )
    return row["id"]


def runtime_check(tx, runtime, model_id):
    require(gateway.enabled(tx) and model_id, "FEATURE_DISABLED")
    model = tx.get("capabilities", model_id)
    info = runtime["meta"].get("matches", {}).get(model_id)
    require(
        info
        and model["data"]["mode"] == "live"
        and model["data"]["enabled"]
        and model["data"]["revision"] == info["revision"]
        and info["available"]
        and runtime["data"]["revision"] == info["runtime_revision"]
        and parse(info["until"]) > tx.now,
        "SCOPE_DENIED",
    )
    provider = model["meta"]["config_ref"].split(".")[1]
    require(info.get("model", gateway.MODELS[provider]) == gateway.MODELS[provider], "SCOPE_DENIED")
    rule = gateway.policy(tx, provider, "call", {"edition": "v1", "values": SAMPLES["v1"]})
    require(
        info["policy"] == digest(rule.model_dump()) and tx.settings.transport is not None, "SCOPE_DENIED"
    )
    tx.guard(lambda: require(parse(info["until"]) > tx.now, "SCOPE_DENIED"))
    return provider


def probe(k, actor, runtime_id, *, only=None):
    def begin(tx):
        require(tx.actor["role"] == "O" and gateway.enabled(tx), "SCOPE_DENIED")
        row = tx.get("capabilities", runtime_id)
        require(row["meta"]["config_ref"] == "gateway.json" and row["data"]["enabled"])
        prior = row["meta"].get("probing")
        require(not prior or parse(prior["until"]) <= tx.now, "CAPACITY_BUSY")
        generation = uid()
        tx.private(row)["meta"]["probing"] = dict(
            id=generation, until=stamp(tx.now + timedelta(minutes=4))
        )
        models = [
            m
            for m in tx.all("capabilities")
            if m["data"]["kind"] == "model" and m["data"]["mode"] == "live" and m["data"]["enabled"]
        ]
        previous = {}
        if only:
            require(only in gateway.MODELS)
            for m in models:
                if m["meta"]["config_ref"] != "api." + only:
                    info = row["meta"].get("matches", {}).get(m["id"])
                    if info and info.get("until") and parse(info["until"]) > tx.now:
                        previous[m["id"]] = info
            models = [m for m in models if m["meta"]["config_ref"] == "api." + only]
            require(len(models) == 1)
        return row["data"]["revision"], generation, models, previous

    revision, gen, models, retained = k.atomic(begin, actor)
    observations = dict(retained)
    for model in models:
        mid = model["id"]
        provider = model["meta"]["config_ref"].split(".")[1]
        rule = k.settings.permits.get(provider)
        rec = dict(
            model=gateway.MODELS[provider],
            available=False,
            reason="unavailable",
            tool_calls=False,
            revision=model["data"]["revision"],
            runtime_revision=revision,
            policy=digest(rule.model_dump()) if rule else None,
        )
        observations[mid] = rec
        if not rule or k.settings.transport is None:
            continue

        def validate(tx, ident):
            from .kernel import current

            prior = tx.actor
            tx.actor = actor
            try:
                current(tx)
            finally:
                tx.actor = prior
            runtime = tx.get("capabilities", runtime_id)
            require(
                runtime["meta"].get("probing", {}).get("id") == gen
                and runtime["data"]["revision"] == revision
                and tx.get("capabilities", mid)["data"]["revision"] == rec["revision"],
                "STALE_VERSION",
            )

        for op in ["probe", "tool_probe"]:
            fields = {"edition": "v1", "values": [1, 2] if op == "probe" else [1, 2, 3]}
            try:
                result = gateway.perform(
                    k,
                    provider,
                    op,
                    fields,
                    [gen, mid, op],
                    lambda policy: k.settings.transport(policy, op, fields),
                    before=validate,
                )
            except DomainError as exc:
                rec.update(available=False, reason=exc.code)
                break
            if op == "probe":
                rec.update(available=result["available"], reason=result.get("reason"))
                if not rec["available"]:
                    break
            else:
                rec["tool_calls"] = result["available"]

    def commit(tx):
        row = tx.get("capabilities", runtime_id)
        require(
            row["data"]["revision"] == revision and row["meta"].get("probing", {}).get("id") == gen,
            "STALE_VERSION",
        )
        row["meta"].pop("probing")
        available = []
        until = stamp(tx.now + timedelta(minutes=15))
        for mid, info in observations.items():
            model = tx.get("capabilities", mid)
            if not model["data"]["enabled"] or model["data"]["revision"] != info["revision"]:
                info.update(available=False, reason="STALE_VERSION")
                continue
            if mid in retained:
                if info["available"] and parse(info["until"]) > tx.now:
                    available.append(mid)
                continue
            info["until"] = until
            if info["available"]:
                available.append(mid)
            tx.touch(model)["data"]["probe"] = dict(
                runtime_id=runtime_id,
                model_ids=[mid],
                structured_output=info["available"],
                tool_calls=info["tool_calls"],
                can_cancel=False,
                can_resume=False,
                usage_units=["calls", "tokens"],
                available=info["available"],
                reason=info["reason"] if not info["available"] else None,
                probed_at=stamp(tx.now),
                revision=info["revision"],
            )
        row["meta"].update(probe_until=until, matches=observations)
        result = dict(
            runtime_id=runtime_id,
            model_ids=available,
            structured_output=bool(available),
            tool_calls=False,
            can_cancel=False,
            can_resume=False,
            usage_units=["calls", "tokens"],
            available=bool(available),
            reason=None if available else "unavailable",
            probed_at=stamp(tx.now),
            revision=revision,
        )
        tx.touch(row)["data"]["probe"] = result
        for a in tx.all("agents"):
            spec = tx.get("agent_specs", a["data"]["current_spec_id"])["data"]["spec"]
            if (
                a["data"]["state"] == "provisioning"
                and spec["runtime_id"] == runtime_id
                and set(available).intersection([spec["model_id"], *spec["fallback_model_ids"]])
            ):
                tx.touch(a)["data"]["state"] = "ready"
        return result

    return k.atomic(commit, actor)


def invoke(k, lease, ctx, read):
    """No task prose, paths, arbitrary files or tools are forwarded."""
    import hashlib
    from .verification import CALCULATION
    from .core import fail

    require(set(lease["criteria"]) <= CALCULATION and not lease["required_tool_ids"], "SCOPE_DENIED")
    refs = [r for r in ctx["input_evidence"] if r["kind"] == "knowledge_version"]
    require(
        all(r["kind"] in ("knowledge_version", "artifact") for r in ctx["input_evidence"]), "SCOPE_DENIED"
    )
    require(len(refs) == 1 and refs[0]["kind"] == "knowledge_version", "SCOPE_DENIED")
    require(all(r["sha256"] == refs[0]["sha256"] for r in ctx["input_evidence"]), "SCOPE_DENIED")
    raw = read(refs[0])
    require(hashlib.sha256(raw).hexdigest() == refs[0]["sha256"], "EVIDENCE_MISMATCH")
    edition = next(
        (n for n, x in SAMPLES.items() if raw == ("x\n" + "".join(str(i) + "\n" for i in x)).encode()),
        None,
    )
    require(edition, "SCOPE_DENIED")
    fields = {"edition": edition, "values": SAMPLES[edition]}
    model = k.row("capabilities", lease["model_id"])
    provider = model["meta"]["config_ref"].split(".")[1]
    rid = lease["run_id"]
    output = None

    def prepare(tx, ident):
        row = tx.get("runs", rid)
        require(
            row["data"]["fence"] == lease["fence"] and row["data"]["model_id"] == model["id"],
            "LEASE_LOST",
        )
        snapshot = tx.get("snapshots", row["data"]["snapshot_id"])
        require(
            row["meta"].get("mode") == "live"
            and model["data"]["mode"] == "live"
            and row["data"]["runtime_id"] == lease["runtime_id"]
            and snapshot["id"] == ctx["snapshot_id"] == lease["snapshot_id"]
            and snapshot["data"]["manifest_hash"] == ctx["input_manifest_hash"]
            and snapshot["data"]["input_evidence"] == ctx["input_evidence"],
            "SNAPSHOT_STALE",
        )
        charge = budget.begin(tx, rid, "provider")
        tx.private(tx.get("_m2_calls", ident))["meta"].update(
            charge=charge,
            run=rid,
            model_id=model["id"],
            model_revision=model["data"]["revision"],
            fence=lease["fence"],
            snapshot_id=snapshot["id"],
            input_manifest_hash=ctx["input_manifest_hash"],
        )
        tx.private(row)["meta"]["provider_call_id"] = ident

    def finish(tx, ident, result):
        nonlocal output
        call = tx.get("_m2_calls", ident)
        charge = tx.get("_charges", call["meta"]["charge"])
        if charge["data"]["state"] in ("started", "unknown"):
            budget.settle(tx, charge["id"], 1 if result is not None else None)
        # Always commit the meter, even when a late response can no longer be used.
        run = tx.get("runs", rid)
        if (
            result is None
            or call["data"]["state"] != "confirmed"
            or call["data"]["elapsed_ms"] > 1000 * call["data"]["deadline_seconds"]
            or not isinstance(result.result, dict)
            or result.result.get("available") is not True
            or not isinstance(result.result.get("answer"), dict)
            or result.result.get("model", gateway.MODELS[provider]) != gateway.MODELS[provider]
            or run["data"]["state"] != "running"
            or run["data"]["stop_requested"]
            or run["meta"]["execution_epoch"] != tx.system["data"]["execution_epoch"]
            or parse(run["data"]["lease_until"]) <= tx.now
        ):
            return
        try:
            output = json.dumps(result.result["answer"], separators=(",", ":"), allow_nan=False).encode()
        except (ValueError, TypeError, RecursionError):
            return
        tx.private(call)["meta"]["output_sha256"] = hashlib.sha256(output).hexdigest()

    data = gateway.perform(
        k,
        provider,
        "call",
        fields,
        [rid, "model"],
        lambda rule: k.settings.transport(rule, "call", fields),
        before=prepare,
        after=finish,
    )
    if output is None or not data["available"]:
        fail("DEPENDENCY_UNAVAILABLE")
    return "application/json", output
