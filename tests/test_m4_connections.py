"""T26. No network. The real wire transport receives an injected httpx transport in tests."""

import asyncio
from datetime import UTC, datetime, timedelta
import json

import httpx
import pytest
from pydantic import ValidationError

from closure import chat_gateway, dialogue
from closure.core import DomainError, uid, stamp
from tests.test_api import pair, write
from tests.test_m4_identity import identity

KEY = "s" + "k-" + "private-fixture-" * 3
CONFIG = dict(
    account="isolated",
    credential_ref="local.deepseek",
    provider="deepseek",
    endpoint="https://api.deepseek.com/chat/completions",
    model="deepseek-flash",
    declared_version="DeepSeek-V4.1-Flash-1214",
    scope="public-test",
    max_calls=12,
    max_micro_usd=100000,
    input_price=300000,
    output_price=1200000,
)


def frames(text="OK", *, model="deepseek-flash", finish="stop", complete=True, usage=True):
    record = dict(id="private-receipt", model=model)
    for chunk in (text[:1], text[1:]):
        yield dict(**record, choices=[dict(delta={"content": chunk}, finish_reason=None)])
    if complete:
        last = dict(**record, choices=[dict(delta={}, finish_reason=finish)])
        if usage:
            last["usage"] = dict(prompt_tokens=10, completion_tokens=2)
        yield last


def data(items):
    return b"".join(b"data: " + json.dumps(d).encode() + b"\n\n" for d in items) + b"data: [DONE]\n\n"


def setup_gateway(k, root, *, callback=None, **extra):
    directory = root / "private"
    directory.mkdir(mode=0o700, exist_ok=True)
    key = directory / "secret.env"
    key.write_text("DEEPSEEK_API_KEY=" + KEY)
    key.chmod(0o600)
    policy = directory / "policy.json"
    cfg = CONFIG | dict(expires=stamp(datetime.now(UTC) + timedelta(hours=1))) | extra
    policy.write_text(json.dumps(cfg))
    policy.chmod(0o600)
    observed = []

    async def handler(req):
        assert req.headers["Authorization"] == "Bearer " + KEY
        assert str(req.url) == CONFIG["endpoint"] and req.method == "POST"
        assert KEY.encode() not in req.content
        body = json.loads(req.content)
        observed.append(body)
        if callback:
            return await callback(req)
        return httpx.Response(200, content=data(frames()))

    k.settings.m4 = True
    k.settings.models = None
    k.settings.chat = chat_gateway.Gateway(policy, key, transport=httpx.MockTransport(handler))
    actor = k.authenticate(k.pair(k.pairing()))
    return actor, observed


def register(k, actor, alias="desk", limit=8, money=40000):
    policy = k.settings.chat.revision
    result = k.command(
        "connection.register",
        dict(alias=alias, policy=policy, max_calls=limit, max_micro_usd=money),
        actor=actor,
    )
    return result["resource"]["id"]


def probe(k, actor, conn, key=None, version=None):
    v = version or k.row("connections", conn)["version"]
    return k.command("connection.probe", dict(connection_id=conn, ceiling_micro_usd=5000), v, actor, key)[
        "resource"
    ]["id"]


def perform(k, ident):
    asyncio.run(dialogue.execute(k, ident))
    return k.row("turns", ident)["data"]


def test_t26_distinct_receipts_caps_idempotency_and_pinned_routes(kernel, tmp_path):
    k = kernel
    actor, sent = setup_gateway(k, tmp_path)
    person = identity(k, "Lin")
    a = register(k, actor, limit=1, money=5000)
    b = register(k, actor, "backup", 3, 15000)
    route = dict(identity_id=person, primary_id=a, backup_id=b)
    with pytest.raises(DomainError):
        k.command("identity.route", route, 1, actor)
    key = uid()
    t1 = probe(k, actor, a, key)
    one = perform(k, t1)
    assert one["state"] == "completed" and one["receipt"] and one["connection_id"] == a
    assert one["input_tokens"] == 10 and one["output_tokens"] == 2
    assert one["actual_micro_usd"] is None
    assert probe(k, actor, a, key, version=1) == t1
    assert perform(k, t1) == one and len(sent) == 1
    with pytest.raises(DomainError) as exc:
        probe(k, actor, a)
    assert exc.value.code == "BUDGET_EXCEEDED"
    two = perform(k, probe(k, actor, b))
    assert two["state"] == "completed" and two["connection_id"] == b
    assert len(sent) == len(k.rows("_m2_calls")) == 2
    assert all(c["data"]["ceiling_micro_usd"] == 5000 for c in k.rows("_m2_calls"))
    assert k.command("identity.route", route, 1, actor)["version"] == 2
    assert k.row("identities", person)["data"]["backup_id"] == b
    with pair(k) as owner:
        visible = owner.get("snapshot?limit=200").text + owner.get("dialogue/gateway").text
        assert "deepseek-flash" in visible
        hidden = str(k.events()) + visible + str(k.rows("_m2_calls")) + str(k.rows("turns"))
        for secret in (KEY, str(tmp_path), "private-receipt"):
            assert secret not in hidden
        assert KEY not in k.settings.chat.journal.read_text()
    assert all(body["stream"] and body["max_tokens"] == 256 for body in sent)


@pytest.mark.parametrize(
    "change",
    [
        {"endpoint": "https://example.invalid/"},
        {"model": "invented"},
        {"declared_version": "changed"},
        {"input_price": None},
        {"input_price": 1000},
        {"output_price": 0},
        {"max_micro_usd": 100001},
        {"max_calls": 13},
        {"provider": "other"},
        {"credential_ref": "../../untrusted"},
        {"extra": "secret"},
    ],
)
def test_t26_policy_rejects_invalid_or_unpriced_routes(kernel, tmp_path, change):
    with pytest.raises((ValidationError, DomainError)):
        setup_gateway(kernel, tmp_path, **change)
    assert kernel.rows("_m2_calls") == []


@pytest.mark.parametrize(
    "fault", ["changed-url", "revoke", "pause", "rotation", "expiry", "secret-mode", "session"]
)
def test_t26_revalidate_between_receipt_and_send(kernel, tmp_path, fault):
    k = kernel
    actor, sent = setup_gateway(k, tmp_path)
    conn = register(k, actor)
    queued = probe(k, actor, conn)
    file = tmp_path / "private" / "policy.json"
    cfg = json.loads(file.read_text())
    if fault == "changed-url":
        file.write_text(json.dumps(cfg | {"endpoint": "http://127.0.0.1"}))
    if fault == "expiry":
        file.write_text(json.dumps(cfg | {"expires": "2020-01-01T00:00:00Z"}))
    if fault == "rotation":
        (file.parent / "secret.env").write_text("DEEPSEEK_API_KEY=" + "x" * 32)
    if fault == "secret-mode":
        (file.parent / "secret.env").chmod(0o644)
    if fault == "session":
        k.revoke_session(actor["session_id"])
    if fault == "pause":
        k.command("system.pause", dict(paused=True, reason="stop"))
    if fault == "revoke":
        k.command(
            "connection.revoke", dict(connection_id=conn), k.row("connections", conn)["version"], actor
        )
    assert perform(k, queued)["state"] in ("failed", "cancelled")
    assert not sent
    assert not k.settings.chat.journal.exists()
    assert not k.rows("_m2_calls")


def test_t26_concurrent_limit_and_independent_counter_survive_new_account(kernel, tmp_path):
    k = kernel
    actor, sent = setup_gateway(k, tmp_path, max_calls=1)
    a, b = register(k, actor, limit=1), register(k, actor, "other", limit=1)
    first, second = probe(k, actor, a), probe(k, actor, b)

    async def both():
        await asyncio.gather(
            dialogue.execute(k, first), dialogue.execute(k, second), dialogue.execute(k, first)
        )

    asyncio.run(both())
    assert len(sent) == 1
    assert len(k.settings.chat.journal.read_text().splitlines()) == 1
    assert len(k.rows("_m2_calls")) == 1
    assert sorted(t["data"]["state"] for t in k.rows("turns")) == ["completed", "failed"]
    with pytest.raises(DomainError):
        probe(k, actor, b)


def test_t26_http_unknown_fields_and_tiny_budget_never_depart(kernel, tmp_path):
    k = kernel
    actor, sent = setup_gateway(k, tmp_path)
    with pair(k) as owner:
        owner.headers["X-CSRF-Token"] = owner.get("session/csrf").json()["csrf_token"]
        catalog = owner.get("dialogue/gateway")
        assert catalog.status_code == 200 and catalog.json()["enabled"]
        spec = dict(alias="test", policy=catalog.json()["policy"], max_calls=2, max_micro_usd=5000)
        for field in ("endpoint", "credential", "api_key", "account", "price", "model", "tools"):
            resp = write(owner, "connection.register", spec | {field: "invalid"})
            assert resp.status_code == 422
        reg = write(owner, "connection.register", spec | {"max_micro_usd": 1})
        assert reg.status_code == 422
        conn = register(k, actor, limit=5, money=5000)
        result = write(owner, "connection.probe", dict(connection_id=conn, ceiling_micro_usd=1), 1)
        assert result.status_code in (409, 422, 429)
    assert not sent and not k.rows("_m2_calls")


@pytest.mark.parametrize(
    "response",
    ["timeout", "redirect", "secret", "truncated", "bad_model", "bad_sse", "rejected", "empty"],
)
def test_t26_errors_redacted_never_retried(kernel, tmp_path, response, caplog):
    async def send(request):
        if response == "timeout":
            raise httpx.ReadTimeout(KEY)
        if response == "redirect":
            return httpx.Response(302, headers={"location": "https://example.invalid"})
        if response == "secret":
            return httpx.Response(200, content=data(frames(KEY)))
        if response == "truncated":
            return httpx.Response(200, content=data(frames(complete=False)))
        if response == "bad_model":
            return httpx.Response(200, content=data(frames(model="wrong")))
        if response == "bad_sse":
            return httpx.Response(200, content=b"data: bad\n\n")
        if response == "empty":
            return httpx.Response(200, content=data(frames("")))
        return httpx.Response(401, text=KEY)

    k = kernel
    actor, sent = setup_gateway(k, tmp_path, callback=send)
    first = probe(k, actor, register(k, actor))
    status = perform(k, first)
    assert status["state"] in ("failed", "unknown")
    assert perform(k, first) == status
    assert len(sent) == 1 and len(k.rows("_m2_calls")) == 1
    assert k.rows("_m2_calls")[0]["data"]["ceiling_micro_usd"] == 5000
    assert (
        KEY
        not in caplog.text + str(k.events()) + str(k.rows("turns")) + k.settings.chat.journal.read_text()
    )


def test_t26_denied_before_transport_and_independent_limit_after_new_database(kernel, tmp_path):
    from closure.db import migrate
    from closure.kernel import Kernel, Settings
    from tests.test_m4_upgrade import empty

    actor, seen = setup_gateway(kernel, tmp_path, max_calls=1)
    gate = kernel.settings.chat
    for text in ("owner secret", KEY, "a" * 8300):
        with pytest.raises(DomainError):
            gate.validate(chat_gateway.request([{"role": "user", "content": text}]))
    with pytest.raises(DomainError):
        gate.validate(chat_gateway.request(chat_gateway.PROBE) | {"max_tokens": 300})
    conn = register(kernel, actor, limit=1)
    assert perform(kernel, probe(kernel, actor, conn))["state"] == "completed"
    assert gate.counts() == (1, 5000)
    with empty() as (engine, _):
        migrate(engine)
        other = Kernel(
            engine, Settings(files=tmp_path / "other", receiver=tmp_path / "alt", m4=True, chat=gate)
        )
        actor = other.authenticate(other.pair(other.pairing()))
        conn = register(other, actor, limit=1)
        with pytest.raises(DomainError) as exc:
            probe(other, actor, conn)
        assert exc.value.code == "BUDGET_EXCEEDED"
        assert not other.rows("_m2_calls")
        assert len(seen) == 1


def test_t26_corrupt_counter_and_missing_credential_fail_closed(kernel, tmp_path):
    actor, seen = setup_gateway(kernel, tmp_path)
    conn = register(kernel, actor)
    gate = kernel.settings.chat
    gate.journal.write_text('{"bad":1}')
    gate.journal.chmod(0o600)
    with pytest.raises(DomainError):
        probe(kernel, actor, conn)
    gate.credential_file.unlink()
    with pair(kernel) as owner:
        assert owner.get("dialogue/gateway").json() == {"enabled": False}
    with pytest.raises(DomainError):
        probe(kernel, actor, conn)
    assert not seen and not kernel.rows("_m2_calls")


def test_t26_price_and_billing_visible_secrets_absent_from_project_export(kernel, tmp_path):
    from tests.support import world
    from closure import backup, export

    k = kernel
    w = world(k)
    actor, seen = setup_gateway(k, tmp_path)
    conn = register(k, actor)
    work = probe(k, actor, conn)
    assert perform(k, work)["state"] == "completed"
    record = k.rows("_m2_calls")[0]
    assert record["data"]["owner_id"] == actor["id"] and record["data"]["work_id"] == work
    assert set(record["data"]["fields"]) == set(chat_gateway.FIELD_POLICY)
    target = export.write(k, actor, w.project, tmp_path / "export")
    result = b"".join(f.read_bytes() for f in target.iterdir())
    assert all(v.encode() not in result for v in (KEY, conn, work, "private-receipt", "local.deepseek"))
    backup.save(k, actor, tmp_path / "checkpoint")
    assert all(
        KEY.encode() not in f.read_bytes() for f in (tmp_path / "checkpoint").rglob("*") if f.is_file()
    )
    assert record["id"] in k.atomic(backup._pending)["model_costs"]
    assert len(seen) == 1
