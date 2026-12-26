"""M2-03a and T16. Fakes deliberately have no network or account access."""

from datetime import timedelta
import json
import pytest
from closure import gateway, budget
from closure.core import stamp, DomainError, GLOBAL
from tests.support import world, worker, task


def permit(kernel, **overrides):
    return gateway.Permit(
        **(
            dict(
                provider="deepseek",
                account="lab",
                purpose="public_csv",
                fields=["edition", "values"],
                operations=["probe", "tool_probe", "call"],
                expires=stamp(kernel.settings.clock() + timedelta(hours=1)),
                max_calls=4,
                max_seconds=40,
                max_micro_usd=20000,
                credential_env="DEEPSEEK_API_KEY",
            )
            | overrides
        )
    )


def enable(kernel, *rules):
    kernel.settings.permits = {p.provider: p for p in rules}
    kernel.atomic(gateway.activate)


def test_t16_default_denial_and_no_preflight_leak(kernel):
    adapter = []
    with pytest.raises(DomainError):
        gateway.perform(
            kernel, "deepseek", "probe", {"edition": "v1"}, "p1", lambda _: adapter.append(True)
        )
    assert not kernel.rows("_m2_calls") and not adapter


@pytest.mark.parametrize(
    "change",
    [
        dict(fields=["edition"]),
        dict(max_micro_usd=1),
        dict(max_calls=0),
        dict(operations=["call"]),
        dict(expires="2020-02-01T03:00:00Z"),
    ],
)
def test_t16_authorize_before_probe(kernel, change):
    events = []
    enable(kernel, permit(kernel, **change))
    with pytest.raises(DomainError):
        gateway.perform(
            kernel,
            "deepseek",
            "probe",
            {"edition": "v1", "values": [1, 2]},
            "p",
            lambda _: events.append(1),
        )
    assert not events and not kernel.rows("_m2_calls")


def test_t16_times_out_after_send_fail_closed(kernel):
    enable(kernel, permit(kernel))

    def fail(_):
        assert kernel.rows("_m2_calls")[0]["data"]["state"] == "reserved"
        raise TimeoutError("provider content should never persist")

    with pytest.raises(DomainError):
        gateway.perform(kernel, "deepseek", "probe", {"edition": "v1"}, "key", fail)
    data = kernel.rows("_m2_calls")[0]["data"]
    assert data["state"] == "unknown" and data["actual_micro_usd"] is None
    assert "provider content" not in json.dumps(data)
    for k in ("key", "new key"):
        with pytest.raises(DomainError):
            gateway.perform(
                kernel, "deepseek", "probe", {"edition": "v1"}, k, lambda _: pytest.fail("retry")
            )


def test_t16_idempotency_and_reservation(kernel):
    enable(kernel, permit(kernel, max_calls=1))
    result = gateway.perform(
        kernel,
        "deepseek",
        "probe",
        {"edition": "v1"},
        "k",
        lambda _: gateway.Reply({"valid": True}, 11, 4),
    )
    assert result == {"valid": True}
    row = kernel.rows("_m2_calls")[0]["data"]
    assert row["state"] == "confirmed" and row["input_tokens"] == 11 and row["output_tokens"] == 4
    assert row["actual_micro_usd"] is None and row["ceiling_micro_usd"] > 0
    for key in ["k", "next"]:
        with pytest.raises(DomainError):
            gateway.perform(
                kernel, "deepseek", "probe", {"edition": "v1"}, key, lambda _: pytest.fail("duplicate")
            )


def test_t16_forbidden_egress_and_scope(kernel):
    enable(kernel, permit(kernel))
    for provider, payload in [
        ("openai", {}),
        ("deepseek", {"private": "x"}),
        ("deepseek", {"edition": "v2", "values": ["bad"]}),
    ]:
        with pytest.raises(DomainError):
            gateway.perform(
                kernel, provider, "probe", payload, "k", lambda _: pytest.fail("out of scope")
            )
    assert not kernel.rows("_m2_calls")


def registered(k, w, ref, kind):
    return k.command(
        "capability.configure",
        dict(alias=ref, kind=kind, mode="live", config_ref=ref, enabled=True, capability_id=None),
    )["resource"]["id"]


def test_t16_route_and_ledger(kernel):
    from closure import live

    w = world(kernel)
    enable(kernel, permit(kernel), permit(kernel, provider="openai", credential_env="OPENAI_API_KEY"))
    runtime = registered(kernel, w, "gateway.json", "runtime")
    for n in ("deepseek", "openai"):
        registered(kernel, w, "api." + n, "model")

    def send(rule, op, fields):
        return gateway.Reply(
            dict(available=rule.provider == "openai", model=rule.provider, reason=None), 14, 6
        )

    kernel.settings.transport = send
    probe = live.probe(kernel, kernel.owner, runtime)
    assert probe["available"] and len(probe["model_ids"]) == 1
    models = [m["id"] for m in kernel.rows("capabilities") if m["data"]["kind"] == "model"]
    assert probe["model_ids"] == models[1:]
    agent = live.agent(kernel.command, w.project, w.spec, runtime, models, "test")
    w.runtime = runtime
    w.worker, w.w, w.worker_token = worker(kernel, w.project, w.runtime)
    w.graph([task("T", assigned_agent_id=agent, criteria=["计算正确"])])
    assert not w.schedule()
    account = kernel.command(
        "budget.configure",
        dict(
            mode="live",
            unit="calls",
            scope=dict(kind="global", id=GLOBAL),
            limit_amount=2,
            parent_id=None,
            account_id=None,
        ),
    )["resource"]["id"]
    taskrow = kernel.rows("tasks")[0]
    if taskrow["data"]["state"] == "blocked":
        kernel.command(
            "task.control",
            dict(task_id=taskrow["id"], action="retry", reason="live budget"),
            taskrow["version"],
        )
    scheduled = w.schedule()
    assert scheduled, kernel.rows("decisions")[-1]["data"]["candidates"]
    [run] = scheduled
    assert run["data"]["model_id"] == models[1]
    assert kernel.row("budgets", account)["data"]["reserved"] == 1
    assert kernel.row("budgets", w.account)["data"]["reserved"] == 0
    lease, actor = w.claim()
    assert lease["model_id"] == models[1]
    kernel.settings.permits.pop("openai")
    with pytest.raises(DomainError):
        kernel.atomic(lambda tx: budget.begin(tx, run["id"], "withdrawn"))
    assert not kernel.rows("_charges")


def test_t16_wire_body_and_no_untrusted_values():
    from closure.providers import body, decode

    for name in ("deepseek", "openai"):
        data = body(name, "call", {"edition": "v1", "values": [2, 4, 6, 8]})
        assert data.get("max_tokens", data.get("max_completion_tokens")) == 256
        assert not data["stream"]
        with pytest.raises(DomainError):
            body(name, "call", {"edition": "v1", "values": [42]})
        assert not decode(
            name,
            "probe",
            {"model": gateway.MODELS[name], "choices": [{"message": {"content": "not json"}}]},
        ).result["available"]
        assert not decode(name, "probe", {"model": "other", "choices": []}).result["available"]


def test_t16_egress_files(tmp_path):
    from closure.providers import read_key

    key = tmp_path / "credential"
    key.write_text("OPENAI_API_KEY=" + "v" * 31 + "\n")
    key.chmod(0o644)
    with pytest.raises(DomainError):
        read_key(key, "OPENAI_API_KEY")
    key.chmod(0o600)
    assert read_key(key, "OPENAI_API_KEY") == "v" * 31
    link = tmp_path / "bad"
    link.symlink_to(key)
    with pytest.raises(OSError):
        read_key(link, "OPENAI_API_KEY")


def test_t16_journal_blocks_ninth_attempt_across_databases(kernel, tmp_path):
    from closure.providers import _slot

    journal = tmp_path / "journal"
    for name in gateway.MODELS:
        rule = permit(
            kernel,
            provider=name,
            max_calls=8,
            max_micro_usd=40000,
            credential_env=name.upper() + "_API_KEY",
        )
        for n in range(8):
            _slot(journal, rule, "probe", {"index": n})
        with pytest.raises(DomainError):
            _slot(journal, rule, "call", {})
    rows = [json.loads(x) for x in journal.read_text().splitlines()]
    assert len(rows) == 16 and sum(r["ceiling_micro_usd"] for r in rows) == 80000


def test_t16_pause_and_unbounded_policy_never_call(kernel):
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        permit(kernel, max_micro_usd=None)
    enable(kernel, permit(kernel))
    kernel.atomic(lambda tx: tx.touch(tx.system)["data"].update(paused=True, reason="test"))
    with pytest.raises(DomainError):
        gateway.perform(
            kernel, "deepseek", "probe", {"edition": "v1"}, "test", lambda rule: pytest.fail("egress")
        )
    assert not kernel.rows("_m2_calls")


def test_t16_tool_probe_timeout_does_not_enable_or_retry(kernel):
    from closure import live

    w = world(kernel)
    enable(kernel, permit(kernel))
    runtime = registered(kernel, w, "gateway.json", "runtime")
    registered(kernel, w, "api.deepseek", "model")

    def timeout(rule, op, fields):
        if op == "probe":
            return gateway.Reply(dict(available=True))
        raise TimeoutError()

    kernel.settings.transport = timeout
    assert live.probe(kernel, kernel.owner, runtime)["model_ids"] == []
    assert not live.probe(kernel, kernel.owner, runtime)["available"]
    assert len(kernel.rows("_m2_calls")) == 2


def test_t16_real_transport_requires_preflight_before_any_file_or_socket(kernel, tmp_path):
    from closure.providers import Transport

    enable(kernel, permit(kernel))
    kernel.settings.transport = Transport({}, tmp_path / "never")
    with pytest.raises(DomainError):
        gateway.perform(
            kernel, "deepseek", "probe", {"edition": "v1"}, "key", lambda rule: pytest.fail("paid probe")
        )
    assert not kernel.rows("_m2_calls")


def test_t16_single_model_refresh_does_not_extend_second_probe(kernel):
    from closure import live

    w = world(kernel)
    enable(kernel, permit(kernel), permit(kernel, provider="openai", credential_env="OPENAI_API_KEY"))
    runtime = registered(kernel, w, "gateway.json", "runtime")
    deep = registered(kernel, w, "api.deepseek", "model")
    registered(kernel, w, "api.openai", "model")
    kernel.settings.transport = lambda *_: gateway.Reply(dict(available=True))
    live.probe(kernel, kernel.owner, runtime)
    first = kernel.row("capabilities", deep)
    live.probe(kernel, kernel.owner, runtime, only="openai")
    assert kernel.row("capabilities", deep) == first
    assert len(kernel.rows("_m2_calls")) == 6


def test_t17_local_help_separately_capped_and_paid_requests_never_split(kernel):
    cli = permit(
        kernel,
        provider="codex",
        purpose="isolated_diff",
        fields=["version"],
        credential_env=None,
        operations=["probe", "call"],
        max_calls=1,
        max_micro_usd=0,
    )
    paid = permit(kernel, max_calls=1)
    enable(kernel, cli, paid)
    for name, payload in [
        ("codex", {"version": "1.0.0"}),
        ("deepseek", {"edition": "v1", "values": [1, 2]}),
    ]:
        gateway.perform(kernel, name, "probe", payload, name + "-help", lambda _: gateway.Reply({}))
        with pytest.raises(DomainError):
            gateway.perform(kernel, name, "probe", payload, name + "-more", lambda _: pytest.fail())
        if name == "codex":
            gateway.perform(kernel, name, "call", payload, name + "-run", lambda _: gateway.Reply({}))
        with pytest.raises(DomainError):
            gateway.perform(kernel, name, "call", payload, name + "-extra", lambda _: pytest.fail())
    assert len(kernel.rows("_m2_calls")) == 3


def test_t16_transport_single_attempt_deadline_revocation_no_leak(kernel, tmp_path, monkeypatch):
    import asyncio
    import httpx
    from closure import providers

    rule = permit(kernel, max_seconds=1)
    key = tmp_path / "credential"
    key.write_text("DEEPSEEK_API_KEY=" + "z" * 32)
    key.chmod(0o600)
    policy = tmp_path / "policy"
    policy.write_text(json.dumps([rule.model_dump()]))
    policy.chmod(0o600)
    journal = tmp_path / "paid"
    transport = providers.Transport({"deepseek": key}, journal, policy)
    attempts = []

    async def handler(request):
        attempts.append(request.method)
        assert str(request.url) == providers.ENDPOINTS["deepseek"]
        if len(attempts) == 1:
            return httpx.Response(
                404, json={"error": {"message": "never stored", "code": "model_not_found"}}
            )
        if len(attempts) == 2:
            return httpx.Response(
                200,
                json={
                    "model": gateway.MODELS["deepseek"],
                    "choices": [
                        {"message": {"content": '{"n":2,"sum":3,"mean":1.5}'}, "finish_reason": "stop"}
                    ],
                },
            )
        await asyncio.sleep(3)
        pytest.fail("deadline")

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kw: httpx.MockTransport(handler))
    args = (rule, "probe", {"edition": "v1", "values": [1, 2]})
    assert transport(*args).result["reason"] == "http_404_model_not_found"
    assert transport(*args).result["available"]
    with pytest.raises(TimeoutError):
        transport(*args)
    policy.write_text("[]")
    with pytest.raises(DomainError):
        transport(*args)
    assert attempts == ["POST"] * 3
    assert "never stored" not in journal.read_text() and "z" * 32 not in journal.read_text()


def test_t17_replacement_is_model_output_and_never_repaired_by_gateway():
    from closure.providers import SOURCE, decode, body
    from closure.hosts import apply_patch

    def response(line):
        return decode(
            "openai",
            "host",
            dict(
                model=gateway.MODELS["openai"],
                choices=[
                    dict(
                        finish_reason="stop",
                        message=dict(content=json.dumps(dict(corrected_source=line))),
                    )
                ],
            ),
        ).result

    request = body("openai", "host", {"patch": "mean.py"})
    assert request["response_format"]["json_schema"]["strict"]
    for op in ("/", "-"):
        line = SOURCE.replace("//", op).strip()
        assert apply_patch({"mean.py": SOURCE}, response(line)["diff"]) == {"mean.py": line + "\n"}
    for bad in (SOURCE.strip(), "first\nsecond", [], None):
        assert not response(bad)["available"]
