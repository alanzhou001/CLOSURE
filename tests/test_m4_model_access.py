"""T26. Settings, native handles, alternate providers and non-resettable caps. No network."""

import asyncio
from datetime import timedelta
import json
import httpx
import pytest
from closure import dialogue, model_access as access
from closure.core import DomainError, uid, stamp
from tests.test_api import pair, write
from tests.test_m4_identity import identity
from tests.test_m4_connections import data, frames, perform
from tests.test_m4_dialogue import start, payload


def allowance(k, **extra):
    now = k.atomic(lambda tx: tx.now)
    return (
        dict(max_calls=20, max_micro_usd=200000, enabled=True, expires=stamp(now + timedelta(hours=8)))
        | extra
    )


def models(k, root, callback=None, **extra):
    calls = []

    def prompt(p):
        return "private-fixture-" + p + "-synthetic"

    async def handler(req):
        body = json.loads(req.content)
        choice = access.CATALOG[body["model"]]
        assert str(req.url) == choice.endpoint
        assert req.headers["Authorization"] == "Bearer " + prompt(choice.provider)
        assert "private-fixture" not in str(body)
        calls.append((choice.provider, body))
        if callback:
            return await callback(req)
        return httpx.Response(200, content=data(frames(model=choice.model)))

    v = access.Vault(root.resolve() / "keys", transport=httpx.MockTransport(handler), prompt=prompt)
    k.settings.m4 = True
    k.settings.models = v
    actor = k.authenticate(k.pair(k.pairing()))
    handles = {p: v.add(p, uid(), lambda: None)["credential_ref"] for p in access.PROVIDERS}
    k.command("account.configure", allowance(k, **extra), actor=actor)
    return actor, calls, handles


def settings(k, handles, model="deepseek-flash", **extra):
    return (
        dict(
            connection_id=None,
            alias=model,
            model=model,
            credential_ref=handles[access.CATALOG[model].provider],
            account_version=k.rows("model_accounts")[0]["version"],
            rates=access.RATE_CARD,
            max_calls=4,
            max_micro_usd=85000,
        )
        | extra
    )


def link(k, actor, h, model="deepseek-flash", **kwargs):
    return k.command("connection.configure", settings(k, h, model, **kwargs), actor=actor)["resource"][
        "id"
    ]


def check_link(k, a, c):
    conn = k.row("connections", c)
    p = dict(connection_id=c, ceiling_micro_usd=conn["data"]["ceiling_micro_usd"])
    return k.command("connection.probe", p, conn["version"], a)["resource"]["id"]


def test_t26_native_prompt_and_redacted_http_handles(kernel, tmp_path):
    k = kernel
    seen = []

    def native(p):
        seen.append(p)
        return "private-fixture-" + p + "-sensitive"

    k.settings.m4 = True
    k.settings.models = access.Vault(tmp_path.resolve() / "keys", prompt=native)
    with pair(k) as owner:
        assert owner.get("models").json()["keys"] == []
        pk = uid()

        def call(**v):
            return owner.post("models/native", json=v, headers={"Idempotency-Key": pk})

        assert call(provider="deepseek").status_code == 403
        owner.headers["X-CSRF-Token"] = owner.get("session/csrf").json()["csrf_token"]
        for p in [
            dict(provider="external"),
            dict(provider="openai", secret="blocked"),
            dict(provider="openai", path="../key"),
        ]:
            assert call(**p).status_code == 422
        assert not seen
        result = call(provider="deepseek")
        assert result.status_code == 200 and "private-fixture" not in result.text
        assert call(provider="deepseek").json() == result.json()
        assert call(provider="openai").status_code == 409
        assert seen == ["deepseek"]
        path = k.settings.models.path(result.json()["credential_ref"])
        assert path.stat().st_mode & 0o777 == 0o600
        assert owner.get("models").json()["keys"] == [result.json()]
        assert write(owner, "account.configure", allowance(k)).status_code == 200
        for response in [owner.get("models"), owner.get("snapshot")]:
            assert (
                response.status_code == 200
                and str(tmp_path) not in response.text
                and "private-fixture" not in response.text
            )
        path.chmod(0o644)
        assert owner.get("models").json()["keys"] == []
        assert "private-fixture" not in str(k.events())
    assert not k.rows("turns")


def test_t26_four_models_distinct_destinations_routes_and_limits(kernel, tmp_path):
    k = kernel
    a, calls, h = models(k, tmp_path)
    ids = [link(k, a, h, m) for m in access.CATALOG]
    for i in ids:
        assert perform(k, check_link(k, a, i))["state"] == "completed"
    assert [p for p, _ in calls] == ["deepseek", "deepseek", "openai", "openai"]
    assert calls[-1][1]["reasoning_effort"]=="none" and "temperature" not in calls[-1][1]
    assert "thinking" not in calls[-1][1] and calls[-1][1]["max_completion_tokens"] == 1024
    assert calls[0][1]["max_tokens"] == 1024 and "max_completion_tokens" not in calls[0][1]
    people = [identity(k, name) for name in ("A", "B")]
    for person, primary, backup in zip(people, ids[:2], ids[1:]):
        k.command("identity.route", dict(identity_id=person, primary_id=primary, backup_id=backup), 1, a)
    thread = start(k, a, people[1])
    p = payload(k, thread, ids[2], "Only this thread")
    with pytest.raises(DomainError, match="BUDGET_EXCEEDED"):
        k.command("turn.request", p, 1, a)
    turn = k.command("turn.request", p | {"ceiling_micro_usd": 7000}, 1, a)["resource"]["id"]
    assert perform(k, turn)["state"] == "completed"
    assert calls[-1][0] == "openai"
    assert len(calls) == 5
    assert k.row("identities", people[0])["data"]["primary_id"] == ids[0]
    assert k.row("identities", people[1])["data"]["primary_id"] == ids[1]
    view = k.atomic(access.catalog, a)
    assert view["calls"] == 5 and view["committed_micro_usd"] == 45000
    assert (
        "private-fixture"
        not in str(view) + str(k.rows("connections")) + k.settings.models.journal.read_text()
    )


@pytest.mark.parametrize(
    "bad", ["rates", "handle", "low", "address", "expires", "key-change", "rotation", "stale", "disabled"]
)
def test_t26_no_send_on_settings_drift(kernel, tmp_path, bad):
    k = kernel
    a, calls, h = models(k, tmp_path)
    p = settings(k, h)
    if bad in ("rates", "handle", "low", "address", "expires"):
        if bad == "rates":
            p["rates"] = "0" * 64
        if bad == "handle":
            p["credential_ref"] = h["openai"]
        if bad == "low":
            p["max_micro_usd"] = 4999
        if bad == "address":
            p["endpoint"] = "https://example.invalid"
        with pytest.raises(DomainError) as caught:
            if bad == "expires":
                k.command("account.configure", allowance(k, expires="2000-01-01T00:00:00Z"), 1, a)
            else:
                k.command("connection.configure", p, actor=a)
        assert caught.value.code in ("INVALID_INPUT", "INVALID_CREDENTIAL", "STALE_VERSION")
    else:
        c = link(k, a, h)
        work = check_link(k, a, c)
        path = k.settings.models.path(h["deepseek"])
        if bad == "key-change":
            path.chmod(0o644)
        elif bad == "rotation":
            path.write_text("DEEPSEEK_API_KEY=replaced-credential-by-owner")
        else:
            k.command("account.configure", allowance(k, enabled=bad != "disabled"), 1, a)
        assert perform(k, work)["state"] in ("cancelled", "failed")
    assert not calls and not k.rows("_m2_calls") and not k.settings.models.book()


def test_t26_money_bound_concurrent_claim_and_edit_without_reset(kernel, tmp_path):
    k = kernel
    a, calls, h = models(k, tmp_path, max_micro_usd=7000)
    c, d = [link(k, a, h, alias=alias, max_micro_usd=7000) for alias in ("north", "south")]
    x, y = check_link(k, a, c), check_link(k, a, d)

    async def race():
        await asyncio.gather(dialogue.execute(k, x), dialogue.execute(k, y))

    asyncio.run(race())
    assert len(calls) == len(k.settings.models.book()) == 1
    win = next(t["data"]["connection_id"] for t in k.rows("turns") if t["data"]["state"] == "completed")
    cfg = settings(k, h, alias="revised", connection_id=win, max_micro_usd=7000)
    k.command("connection.configure", cfg, 2, a)
    with pytest.raises(DomainError) as caught:
        check_link(k, a, win)
    assert caught.value.code == "BUDGET_EXCEEDED"
    assert k.atomic(access.catalog, a)["committed_micro_usd"] == 5000
    assert k.row("connections", win)["data"]["verified"]
    assert len(k.rows("connections")) == 2


def test_t26_invalid_local_input_preserves_session_and_creates_no_key(kernel, tmp_path):
    k = kernel
    k.settings.m4 = True
    k.settings.models = access.Vault(tmp_path.resolve() / "keys", prompt=lambda p: "short")
    with pair(k) as client:
        client.headers["X-CSRF-Token"] = client.get("session/csrf").json()["csrf_token"]
        result = client.post(
            "models/native", json={"provider": "deepseek"}, headers={"Idempotency-Key": uid()}
        )
        assert result.status_code == 422 and "short" not in result.text
        assert client.get("models").json()["keys"] == []
        assert client.get("snapshot").status_code == 200
    assert not list(k.settings.models.root.iterdir()) and not k.rows("turns")


def test_t26_linked_key_prepared_without_consent_has_no_paid_access(kernel, tmp_path):
    k = kernel
    k.settings.m4 = True
    vault = access.Vault(tmp_path.resolve() / "keys")
    k.settings.models = vault
    secret = tmp_path / "existing.env"
    secret.write_text("DEEPSEEK_API_KEY=private-fixture-synthetic-preconfigured\n")
    secret.chmod(0o600)
    manifest = vault.root / "linked.json"
    manifest.write_text(json.dumps({"deepseek.local": str(secret.resolve())}))
    manifest.chmod(0o600)
    a = k.authenticate(k.pair(k.pairing()))
    catalog = k.atomic(access.catalog, a)
    assert catalog["keys"] == [dict(credential_ref="deepseek.local", provider="deepseek")]
    assert catalog["calls"] == catalog["committed_micro_usd"] == 0
    assert str(secret) not in str(catalog) and "private-fixture" not in str(catalog)
    with pytest.raises(DomainError) as denied:
        k.atomic(access.account, a)
    assert denied.value.code == "FEATURE_DISABLED"
    assert not k.rows("connections") and not k.rows("model_accounts") and not k.rows("turns")
    assert not vault.journal.exists()
    manifest.chmod(0o644)
    assert k.atomic(access.catalog, a)["keys"] == []
