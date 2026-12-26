"""T19 orchestration. No provider SDK, real CLI, credential file or live lab."""

import sys
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from closure import gateway, host_pilot, mcp_adapter, stages
from closure.core import DomainError

from scripts import m2_live as drill
from tests.test_m2_gateway import enable, permit
from tests.test_m2_host_pilot import PATCH, PIN, LocalCLI
from tests.test_m2_mcp_pilot import rule


@pytest.fixture
def pilots(kernel, monkeypatch, tmp_path):
    monkeypatch.setattr(drill, "HOME", tmp_path)
    monkeypatch.setattr(drill, "preflight", lambda: {"fixture": "offline"})
    monkeypatch.setattr(host_pilot, "HostAdapter", LocalCLI)
    peer = Path(__file__).parent / "fixtures" / "m2_mcp_stdio.py"
    trace = tmp_path / "mcp-trace"
    monkeypatch.setattr(
        mcp_adapter,
        "_argv",
        lambda: (sys.executable, "-I", "-S", "-B", "-u", str(peer), "normal", str(trace)),
    )
    settings = {
        "fields": ["edition", "values", "patch"],
        "operations": ["probe", "tool_probe", "call", "host"],
        "max_calls": 8,
        "max_micro_usd": 40000,
    }
    cli = {
        "operations": ["probe", "call"],
        "fields": ["version", "model", "patch", "test"],
        "purpose": "isolated_diff",
        "max_calls": 8,
        "max_micro_usd": 0,
        "credential_env": None,
    }
    enable(
        kernel,
        permit(kernel, **settings),
        permit(kernel, provider="openai", credential_env="OPENAI_API_KEY", **settings),
        rule(kernel),
        *(permit(kernel, provider=n, **cli) for n in ("codex", "claude")),
    )
    info = SimpleNamespace(sent=[], fault=None, trace=trace)

    def transport(rule, op, fields):
        info.sent.append((rule.provider, op, fields.get("edition")))
        if op == "host":
            return gateway.Reply(
                {"available": True, "model": gateway.MODELS[rule.provider], "diff": PATCH}, 30, 22
            )
        vals = fields["values"]
        if info.fault == "timeout" and op == "call":
            raise TimeoutError("this fixture string must never be persisted")
        answer = {"n": len(vals), "sum": sum(vals), "mean": sum(vals) / len(vals)}
        if info.fault == "wrong" and op == "call":
            answer["mean"] = 999
        return gateway.Reply({"available": True, "answer": answer}, 30, 22)

    kernel.settings.transport = transport

    def run(action, refresh=False):
        return drill.run(
            kernel,
            SimpleNamespace(
                action=action,
                refresh=refresh,
                kind="codex",
                version="1.2.3",
                sha256=PIN,
                binary=Path("/fixture-not-installed"),
            ),
        )

    info.run = run
    run("preflight")
    run("models")
    pair = []
    for kind in ("codex", "claude"):
        report = {"status": "succeeded", "kind": kind, "sha256": PIN, "version": "1.2.3"}
        drill.save(kind, report)
        kernel.atomic(lambda tx, kind=kind, report=report: stages.record(tx, kind, True, report))
        pair.append(kernel.atomic(lambda tx, kind=kind: stages.latest(tx, kind)))
    drill.save("T17", pair)
    kernel.atomic(lambda tx: stages.record(tx, "T17", True, pair))
    assert run("read")["available"]
    info.sent.clear()
    return info


def test_t19_fresh_probe_v2_mcp_and_both_pilots_are_single_use(kernel, pilots):
    r = pilots.run("research", True)
    assert r["values"] == {"n": 4, "sum": 24, "mean": 6} and r["mcp"]["sha256"] == r["input_sha256"]
    assert r["mcp"]["edition"] == "v2" and r["usage"]["state"] == "confirmed"
    assert pilots.run("research", True) == r
    assert pilots.sent == [("deepseek", "call", "v2")]
    eng = pilots.run("engineering")
    assert eng["status"] == "succeeded" and not eng["repository_write"]
    assert pilots.run("engineering") == eng
    assert pilots.sent == [("deepseek", "call", "v2"), ("openai", "host", None)]
    assert pilots.trace.read_text().splitlines().count("tools/call") == 2
    assert kernel.atomic(lambda tx: stages.latest(tx, "T19"))["passed"]


@pytest.mark.parametrize("selective_probe", [False, True])
def test_t19_expiry_requires_explicit_refresh_and_reuses_mcp(kernel, pilots, selective_probe):
    real = kernel.settings.clock
    kernel.settings.clock = lambda: real() + timedelta(minutes=16)
    if selective_probe:
        # Refreshing another expired provider drops the old DeepSeek runtime
        # match. Its last successful model observation is still available.
        from closure import live

        live.probe(kernel, kernel.owner, drill.load("bindings")["runtime"], only="openai")
        pilots.sent.clear()
    with pytest.raises(DomainError):
        pilots.run("research")
    assert pilots.sent == [] and len(kernel.rows("tasks")) == 2
    assert not kernel.atomic(lambda tx: stages.latest(tx, "research"))["passed"]
    r = pilots.run("research", True)
    assert r["status"] == "succeeded" and r["refreshed"]
    assert pilots.sent == [
        ("deepseek", "probe", "v1"),
        ("deepseek", "tool_probe", "v1"),
        ("deepseek", "call", "v2"),
    ]
    assert pilots.trace.read_text().splitlines().count("tools/call") == 2


@pytest.mark.parametrize("failure", ["timeout", "wrong"])
def test_t19_failed_or_unknown_call_does_not_replay(kernel, pilots, failure, tmp_path):
    pilots.fault = failure
    for _ in range(2):
        with pytest.raises(DomainError):
            pilots.run("research", True)
    assert pilots.sent == [("deepseek", "call", "v2")]
    assert not kernel.atomic(lambda tx: stages.latest(tx, "research"))["passed"]
    assert not kernel.atomic(lambda tx: stages.latest(tx, "T19"))["passed"]
    attempts = list(tmp_path.glob("attempt-*.json"))
    assert attempts and "this fixture string" not in "".join(f.read_text() for f in attempts)


def test_t19_stale_dependencies_cannot_reuse_a_prior_pass(kernel, pilots):
    pilots.run("research")
    pilots.run("engineering")
    kernel.atomic(lambda tx: stages.record(tx, "T17", False, {"retired": True}))
    with pytest.raises(DomainError):
        pilots.run("engineering")
    assert not kernel.atomic(lambda tx: stages.latest(tx, "T19"))["passed"]
    assert pilots.sent == [("deepseek", "call", "v2"), ("openai", "host", None)]


def test_t19_parallel_requests_start_only_one_model_call(kernel, pilots):
    from tests.test_runtime_transactions import race

    def execute():
        try:
            return pilots.run("research")["status"]
        except DomainError as err:
            return err.code

    outcomes = race(execute, execute)
    assert "succeeded" in outcomes and set(outcomes) <= {"succeeded", "EFFECT_UNKNOWN"}
    assert pilots.sent == [("deepseek", "call", "v2")]
    assert len(kernel.rows("_m2_pilots")) == 1
    assert pilots.trace.read_text().splitlines().count("tools/call") == 2


def test_t19_main_rejects_an_unknown_host_without_repeating_the_attempt(
    kernel, pilots, monkeypatch, tmp_path, capsys
):
    # Exercise CLI parsing, error handling and evidence persistence entirely
    # in process. No real configuration, executable or service is consulted.
    monkeypatch.setattr(drill, "OUT", tmp_path)
    monkeypatch.setattr(drill, "open_kernel", lambda: kernel)
    monkeypatch.setattr(gateway, "load_policy", lambda path: kernel.settings.permits)
    invoked = []

    def failed_host(k, args):
        invoked.append(args.kind)
        return {"status": "unknown", "reason": "unknown_fixture", "usage": []}

    monkeypatch.setattr(drill, "host", failed_host)
    monkeypatch.setenv("CLOSURE_M2_DRILL", "authorized")
    for key in ("CLOSURE_HOME", "CLOSURE_SCHEMA", "CLOSURE_M2_POLICY", "CLOSURE_URL"):
        monkeypatch.setenv(key, "unused")
    drill.save("schema", "offline_test")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "m2_live.py",
            "engineering",
            "--kind",
            "codex",
            "--sha256",
            PIN,
            "--binary",
            "/fixture-not-installed",
            "--version",
            "1.2.3",
        ],
    )
    for _ in range(2):
        with pytest.raises(SystemExit) as failed:
            drill.main()
        assert failed.value.code == 1
    assert invoked == ["codex"] and not pilots.sent
    assert len(list(tmp_path.glob("attempt-*.json"))) == 2
    assert not kernel.atomic(lambda tx: stages.latest(tx, "T19"))["passed"]
    assert "fixture-not-installed" not in capsys.readouterr().out
