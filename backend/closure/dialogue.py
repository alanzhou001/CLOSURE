"""Owner-approved dialogue work. Probe and text turns share one kernel-owned ledger.

POST records a versioned work item. Only its atomic queued -> running transition
can consume the transport. Reading history and resuming a browser never trigger it.
"""

import asyncio
import time
from . import chat_gateway, gateway
from .core import DomainError, digest, require, stamp
from .gateway import REQUEST_CAP

ACTIVE = ("queued", "running")


def enabled(tx):
    return (
        tx.settings.m4
        and tx.settings.chat is not None
        and not tx.settings.permits
        and not tx.system["data"]["live_effects"]
        and not tx.system["meta"].get("recovery_id")
    )


def _gate(tx):
    require(enabled(tx), "FEATURE_DISABLED", "请先配置本机对话授权。")
    gate = tx.settings.chat
    gate.check(tx)
    return gate


def _ledger(tx):
    return [r["data"] for r in tx.all("_m2_calls") if r["data"].get("work_id")]


def _spent(tx, gate):
    current = _ledger(tx)
    count, amount = gate.counts()
    return max(len(current), count), max(sum(e["ceiling_micro_usd"] for e in current), amount)


def catalog(tx):
    require(tx.settings.m4, "FEATURE_DISABLED")
    require(tx.actor["role"] == "O", "SCOPE_DENIED")
    try:
        gate = _gate(tx)
        calls, cost = _spent(tx, gate)
    except DomainError:
        return {"enabled": False}
    return dict(
        enabled=True,
        **gate.policy.model_dump(),
        policy=gate.revision,
        ceiling_micro_usd=REQUEST_CAP,
        calls=calls,
        committed_micro_usd=cost,
    )


def allowed(tx, conn, *, verified=False, report=False):
    d = conn["data"]
    if d.get("managed"):
        from .model_access import resolve

        gate = resolve(tx, conn, report=report)
        if verified:
            require(d["verified"], "SCOPE_DENIED", "请先探测连接。")
        return gate
    gate = _gate(tx)
    require(
        d["enabled"]
        and d["policy"] == gate.revision
        and conn["meta"]["key_version"] == gate._key_version
        and d["account"] == gate.policy.account
        and d["model"] == gate.policy.model
        and d["declared_version"] == gate.policy.declared_version
        and d["input_price"] == gate.policy.input_price
        and d["output_price"] == gate.policy.output_price
        and d["credential_ref"] == gate.policy.credential_ref
        and d["usage_scope"] == gate.policy.scope
        and d["expires"] == gate.policy.expires
        and d["capabilities"] == ["text", "stream"]
        and d["provider"] == gate.policy.provider
        and d["endpoint"] == gate.policy.endpoint,
        "SCOPE_DENIED",
        "该连接已撤销或策略已变化。",
    )
    if verified:
        require(d["verified"], "SCOPE_DENIED", "请先探测连接。")
    return gate


def capacity(tx, conn):
    if conn["data"].get("managed"):
        from .model_access import capacity as check

        return check(tx, conn)
    gate = tx.settings.chat
    d = conn["data"]
    count, cost = _spent(tx, gate)
    linked = [e for e in _ledger(tx) if e["connection_id"] == conn["id"]]
    require(
        count < gate.policy.max_calls
        and cost + REQUEST_CAP <= gate.policy.max_micro_usd
        and len(linked) < d["max_calls"]
        and sum(e["ceiling_micro_usd"] for e in linked) + REQUEST_CAP <= d["max_micro_usd"],
        "BUDGET_EXCEEDED",
        "本连接或共享账户额度不足。",
    )


def command(tx, name, p, version):
    if name == "connection.register":
        gate = _gate(tx)
        cfg = gate.policy
        require(p["policy"] == gate.revision, "STALE_VERSION")
        require(
            p["max_calls"] <= cfg.max_calls and p["max_micro_usd"] <= cfg.max_micro_usd, "BUDGET_EXCEEDED"
        )
        require(all(r["data"]["alias"] != p["alias"] for r in tx.all("connections")), "STALE_VERSION")
        require("sk-" not in p["alias"].lower() and p["alias"].strip() == p["alias"])
        return tx.add(
            "connections",
            dict(
                **p,
                enabled=True,
                verified=False,
                provider=cfg.provider,
                model=cfg.model,
                declared_version=cfg.declared_version,
                account=cfg.account,
                credential_ref=cfg.credential_ref,
                endpoint=cfg.endpoint,
                input_price=cfg.input_price,
                output_price=cfg.output_price,
                expires=cfg.expires,
                usage_scope=cfg.scope,
                capabilities=["text", "stream"],
            ),
            dict(key_version=gate._key_version),
        )
    if name == "identity.route":
        person = tx.get("identities", p["identity_id"])
        require(not person["meta"].get("temporary"), "SCOPE_DENIED")
        tx.check_version(person, version)
        if p["backup_id"]:
            require(p["primary_id"] and p["primary_id"] != p["backup_id"])
        for i in (p["primary_id"], p["backup_id"]):
            if i:
                allowed(tx, tx.get("connections", i), verified=True)
        tx.touch(person)["data"].update(primary_id=p["primary_id"], backup_id=p["backup_id"])
        return person
    conn = tx.get("connections", p["connection_id"])
    tx.check_version(conn, version)
    if name == "connection.revoke":
        require(conn["data"]["enabled"], "INVALID_TRANSITION")
        tx.touch(conn)["data"].update(enabled=False, verified=False)
        for row in tx.all("turns"):
            if row["data"]["connection_id"] == conn["id"] and row["data"]["state"] in ACTIVE:
                cancel(tx, row)
        return conn
    require(name == "connection.probe")
    allowed(tx, conn)
    require(
        not any(
            t["data"]["state"] in ACTIVE and t["data"]["connection_id"] == conn["id"]
            for t in tx.all("turns")
        ),
        "CAPACITY_BUSY",
    )
    return enqueue(tx, conn, p["ceiling_micro_usd"], chat_gateway.PROBE)


def enqueue(tx, conn, ceiling, messages, *, thread=None, meta=None, intake=None, signal=None):
    require(tx.actor["role"] == "O" and tx.session_id and tx.actor.get("_hash"), "SCOPE_DENIED")
    require(ceiling == conn["data"].get("ceiling_micro_usd", REQUEST_CAP), "BUDGET_EXCEEDED")
    capacity(tx, conn)
    gate = allowed(tx, conn)
    body = getattr(gate, "request", chat_gateway.request)(messages)
    gate.validate(body)
    d = conn["data"]
    data = dict(
        connection_id=conn["id"],
        connection_version=conn["version"],
        conversation_id=thread["id"] if thread else None,
        provider=d["provider"],
        model=d["model"],
        account=d["account"],
        purpose="coordination" if signal else "planning" if intake else "dialogue" if thread else "probe",
        state="queued",
        reason=None,
        started_at=stamp(tx.now),
        ended_at=None,
        request_digest=digest(body),
        receipt=None,
        ceiling_micro_usd=ceiling,
        actual_micro_usd=None,
        input_tokens=None,
        output_tokens=None,
        dispatched=False,
    )
    if signal:
        data["signal_id"]=signal["id"]
    if intake:
        data["intake_id"] = intake["id"]
    private = dict(
        owner_id=tx.actor["id"],
        epoch=tx.system["data"]["execution_epoch"],
        session_id=tx.session_id,
        **(meta or {}),
    )
    if d.get("managed"):
        from .model_access import account

        private["account_version"] = account(tx)["version"]
        private.update(input_price=d["input_price"],output_price=d["output_price"])
    return tx.add("turns", data, private)


def _validate(tx, row):
    d, m = row["data"], row["meta"]
    require(
        not tx.system["data"]["paused"] and tx.system["data"]["execution_epoch"] == m["epoch"], "PAUSED"
    )
    if d["purpose"] == "execution":
        from .execution_runtime import current

        return current(tx, row)
    expires = tx.c.exec_driver_sql(
        """SELECT expires_at FROM tokens WHERE role='O'
        AND NOT revoked AND actor->>'session_id'=%s AND actor->>'instance_epoch'=%s""",
        (m["session_id"], tx.system["meta"]["instance_epoch"]),
    ).scalar()
    require(expires and expires > tx.now, "INVALID_CREDENTIAL")
    tx.guard(lambda: require(expires > tx.now, "INVALID_CREDENTIAL"))
    conn = tx.get("connections", d["connection_id"])
    tx.check_version(conn, d["connection_version"])
    if conn["data"].get("managed"):
        from .model_access import account

        tx.check_version(account(tx), m["account_version"])
    allowed(tx, conn, verified=d["purpose"] in ("dialogue", "planning","coordination"))
    if d["purpose"]=="coordination":
        from .followup import reconstruct

        reconstruct(tx,row)
    if d["purpose"] == "planning":
        from .planner_gateway import validate_scope

        validate_scope(tx, row)
    if d["purpose"] == "dialogue":
        from .conversations import validate_scope

        validate_scope(tx, row)
    return conn


def _begin(tx, work, approved=None):
    row = tx.get("turns", work)
    d, m = row["data"], row["meta"]
    if d["state"] != "queued":
        return
    conn = _validate(tx, row)
    if d["purpose"] == "execution":
        require(approved, "SCOPE_DENIED")
        messages = approved
    elif d["purpose"] == "dialogue":
        from .conversations import reconstruct

        messages = reconstruct(tx, row)
    elif d["purpose"] == "coordination":
        from .followup import reconstruct

        messages = reconstruct(tx, row)
    elif d["purpose"] == "planning":
        from .planner_gateway import reconstruct

        messages = reconstruct(tx, row)
    else:
        messages = chat_gateway.PROBE
    gate = allowed(tx, conn, report=d["purpose"] == "execution" and m["step"] == "report")
    body = getattr(gate, "request", chat_gateway.request)(messages)
    require(d["request_digest"] == digest(body), "STALE_VERSION")
    gate.validate(body)
    from .execution_runtime import convert

    call = gateway.meter(
        tx,
        d["provider"],
        d["purpose"],
        body,
        ["dialogue", work],
        d["ceiling_micro_usd"],
        d["account"],
        d["purpose"],
        conn["data"]["policy"],
        45,
        lambda: convert(tx, row) if d["purpose"] == "execution" else capacity(tx, conn),
        connection_id=conn["id"],
        managed=conn["data"].get("managed", False),
        work_id=work,
        owner_id=m["owner_id"],
        model=d["model"],
        declared_version=conn["data"]["declared_version"],
        connection_version=conn["version"],
    )
    m.update(call_id=call)
    tx.touch(row)["data"].update(state="running", dispatched=True)
    return body, gate


def _active(tx, work, text=None):
    row = tx.get("turns", work)
    require(row["data"]["state"] == "running", "INVALID_TRANSITION")
    _validate(tx, row)
    if text is not None and row["data"]["purpose"] == "dialogue":
        tx.private(row)["meta"]["partial"] = text


def _complete(tx, row, state, reason=None):
    tx.touch(row)["data"].update(state=state, reason=reason, ended_at=stamp(tx.now))
    row["meta"].pop("partial", None)


def cancel(tx, row):
    require(row["data"]["state"] in ACTIVE, "INVALID_TRANSITION")
    _complete(tx, row, "cancelled", "CANCELLED")


def _end(tx, work, reply, elapsed, error):
    row = tx.get("turns", work)
    d, m = row["data"], row["meta"]
    if d["state"] == "queued":
        _complete(tx, row, "failed", error)
        return
    if "call_id" not in m:
        return
    call = tx.get("_m2_calls", m["call_id"])
    if call["data"]["state"] != "reserved":
        return
    status = gateway.settle(tx, call["id"], reply, elapsed)
    bill = call["data"]
    if reply and reply.result.get("model"):
        bill["reported_model"] = reply.result["model"]
    tx.touch(row)["data"].update(
        {key: bill[key] for key in ("input_tokens", "output_tokens", "actual_micro_usd", "receipt")}
    )
    if d["purpose"] == "execution":
        from .execution_runtime import end

        end(tx, row, status)
    if d["state"] == "cancelled":
        return
    try:
        conn = _validate(tx, row)
    except DomainError as exc:
        _complete(tx, row, "cancelled", exc.code)
        return
    if status != "confirmed" or not reply:
        _complete(tx, row, "unknown", error or "NO_RECEIPT")
        return
    if reply.result.get("error"):
        _complete(tx, row, "failed", reply.result["error"])
        return
    answer = reply.result["text"]
    if d["purpose"] == "probe":
        if answer.strip().upper() != "OK":
            _complete(tx, row, "failed", "UNEXPECTED_REPLY")
            return
        tx.touch(conn)["data"]["verified"] = True
    elif d["purpose"] == "coordination":
        from .followup import accept

        try:
            accept(tx,row,answer)
        except DomainError as exc:
            _complete(tx,row,"failed",exc.code)
            return
    elif d["purpose"] == "planning":
        from .planner_gateway import accept, reject

        try:
            accept(tx, row, answer)
        except DomainError as exc:
            reject(tx, row, exc)
            _complete(tx, row, "failed", exc.code)
            return
    else:
        m["answer"] = answer
    _complete(tx, row, "completed")


def recover(tx):
    """No replay on cold start. Orphaned reservations retain the full amount."""
    require(tx.actor["role"] == "K", "SCOPE_DENIED")
    for row in tx.all("turns"):
        if row["data"]["state"] in ACTIVE or row["meta"].get("call_id"):
            _end(tx, row["id"], None, 0, "INTERRUPTED")


async def execute(kernel, work, *, approved=None):
    """Keep network I/O outside transactions. A client disconnect never owns the upstream request."""

    def atomic(fn):
        return asyncio.to_thread(kernel.atomic, fn)

    try:
        body = await atomic(lambda tx: _begin(tx, work, approved))
    except DomainError as exc:
        code = exc.code
        await atomic(
            lambda tx: (
                _end(tx, work, None, 0, code)
                if tx.get("turns", work)["data"]["state"] == "queued"
                else None
            )
        )
        return
    if not body:
        return
    start = time.monotonic()
    last = 0.0

    async def flush(text):
        nonlocal last
        if time.monotonic() - last > 0.06:
            await atomic(lambda tx: _active(tx, work, text))
            last = time.monotonic()

    async def admit():
        await atomic(lambda tx: _active(tx, work))

    reply = None
    error = None
    payload, gate = body
    sender = asyncio.create_task(gate.stream(work, payload, flush, admit))
    try:
        while not sender.done():
            done, _ = await asyncio.wait([sender], timeout=0.15)
            if not done:
                await admit()
        reply = sender.result()
    except DomainError as exc:
        error = exc.code
    except Exception:
        # The original exception and response may contain credentials.
        error = "NO_RECEIPT"
    finally:
        sender.cancel()
        await asyncio.gather(sender, return_exceptions=True)
        elapsed = time.monotonic() - start
        try:
            await atomic(lambda tx: _end(tx, work, reply, elapsed, error))
        except DomainError as exc:
            if exc.code not in {
                "SNAPSHOT_STALE",
                "INVALID_CREDENTIAL",
                "SCOPE_DENIED",
                "STALE_VERSION",
                "LEASE_LOST",
                "APPROVAL_STALE",
            }:
                raise
            # A commit guard may have expired after the last validation. The model has
            # already run. Roll back the answer and record the receipt without resending.
            reason = exc.code

            def settle_only(tx):
                row = tx.get("turns", work)
                if row["data"]["state"] == "running":
                    _complete(tx, row, "cancelled", reason)
                _end(tx, work, reply, elapsed, reason)

            await atomic(settle_only)
