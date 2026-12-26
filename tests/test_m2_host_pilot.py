"""T17/T19 pilot orchestration with a local HTTP CLI double and no paid calls."""

import hashlib
import http.client
import json
from datetime import timedelta
from pathlib import Path

import pytest
from closure import gateway, host_pilot, stages
from closure.core import stamp
from closure.hosts import HostResult
from closure.providers import PATCH_PROMPT, SOURCE

PATCH = "--- a/mean.py\n+++ b/mean.py\n@@ -1 +1 @@\n-" + SOURCE + "+" + SOURCE.replace("//", "/")
PIN = hashlib.sha256(b"uninstalled native fixture").hexdigest()


class LocalCLI:
    """Exercise the loopback protocol and real ledger separately from the sandbox tests."""

    def __init__(self, cfg, authorize, *, verify, active):
        self.cfg = cfg
        self.authorize = authorize
        self.verify = verify
        self.active = active

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def permit(self, op, job=None):
        cfg = self.cfg
        manifest = {
            "kind": cfg.kind,
            "version": cfg.version,
            "sha256": cfg.sha256,
            "model": cfg.model,
            "account": cfg.account,
            "revision": cfg.revision,
            "provider": cfg.provider,
            "endpoint_port": cfg.endpoint_port if job else None,
            "calls": int(job is not None),
            "seconds": job.timeout_seconds if job else 10,
        }
        if job:
            manifest.update(
                grant=job.grant,
                policy=job.policy,
                inputs=job.inputs,
                prompt_sha256=hashlib.sha256(job.prompt.encode()).hexdigest(),
                files_sha256=hashlib.sha256(
                    json.dumps(job.files, sort_keys=True, separators=(",", ":")).encode()
                ).hexdigest(),
            )
        self.authorize(op, manifest)
        assert self.active()

    def probe(self):
        self.permit("probe")
        return HostResult("available", "protocol_only", self.cfg.version, seconds=1, elapsed_ms=22)

    def execute(self, job):
        self.permit("call", job)
        cfg = self.cfg
        assert job.files == {"mean.py": SOURCE} and job.prompt == PATCH_PROMPT
        client = http.client.HTTPConnection("127.0.0.1", cfg.endpoint_port, timeout=4)
        codex = cfg.kind == "codex"
        url = f"/{cfg.endpoint_nonce}/v1/" + ("responses" if codex else "messages")
        body = {"model": cfg.model, "stream": False}
        if codex:
            body["input"] = job.prompt
        else:
            body.update(messages=[{"role": "user", "content": job.prompt}], max_tokens=256)
        try:
            client.request(
                "POST",
                url,
                body=json.dumps(body),
                headers={
                    "Authorization": "Bearer " + cfg.bridge_token,
                    "Content-Type": "application/json",
                },
            )
            result = client.getresponse()
            if result.status != 200:
                return HostResult("unknown", "host_failed", cfg.version, 1, 1, 35)
            payload = json.loads(result.read())
        finally:
            client.close()
        diff = (payload["output"][0] if codex else payload)["content"][0]["text"]
        try:
            from closure.hosts import apply_patch

            log = self.verify(apply_patch(job.files, diff))
        except ValueError:
            return HostResult("failed", "verification_failed", cfg.version, 1, 1, 45)
        return HostResult("succeeded", "verified", cfg.version, 1, 1, 52, diff, log, False)


@pytest.fixture(params=[("codex", "openai"), ("claude", "deepseek")])
def local(request, kernel, monkeypatch):
    kind, provider = request.param

    def permit(name, **extra):
        fields = {
            "provider": name,
            "account": "offline",
            "expires": stamp(kernel.settings.clock() + timedelta(hours=1)),
            "max_calls": 6,
            "max_seconds": 40,
            "max_micro_usd": 0,
        }
        return gateway.Permit(**(fields | extra))

    host = permit(
        kind,
        purpose="isolated_diff",
        fields=["version", "model", "patch", "test"],
        operations=["probe", "call"],
    )
    model = permit(
        provider,
        purpose="public_csv",
        fields=["patch"],
        operations=["host"],
        credential_env=provider.upper() + "_API_KEY",
        max_micro_usd=30000,
    )
    kernel.settings.permits = {kind: host, provider: model}
    kernel.atomic(gateway.activate)
    requests = []

    def transport(rule, op, fields):
        assert rule == model and op == "host" and fields == {"patch": "mean.py"}
        assert [row["data"]["state"] for row in kernel.rows("_m2_calls")] == [
            "confirmed",
            "reserved",
            "reserved",
        ]
        requests.append(op)
        return gateway.Reply(
            {"model": gateway.MODELS[provider], "available": True, "diff": PATCH},
            50,
            41,
            receipt="private-123",
        )

    kernel.settings.transport = transport
    monkeypatch.setattr(host_pilot, "HostAdapter", LocalCLI)

    def run(*, actor=None, **opts):
        return host_pilot.run_host(
            kernel, actor or kernel.owner, kind, Path("/not-installed"), PIN, "1.2.3", provider, **opts
        )

    return run, requests, kind, provider


def unlock(k):
    k.atomic(lambda tx: stages.record(tx, "M2-03a", True, {"fixture": True}))


def test_t17_gate_then_independently_metered_patch_and_tests(kernel, local):
    run, sent, kind, provider = local
    assert run()["status"] == "unavailable"
    unlock(kernel)
    assert run(actor=kernel.internal)["status"] == "unavailable"
    assert not sent and not kernel.rows("_m2_calls")
    result = run()
    assert result["status"] == "succeeded", result
    assert result["diff"] == PATCH and "passed" in result["test_log"]
    assert result["version"] == "1.2.3" and result["sha256"] == PIN
    assert result["bridge"]["completed"]
    assert not result["execution"]["resumable"]
    assert sent == ["host"] and len(result["usage"]) == 3
    assert [item["operation"] for item in result["usage"]] == ["probe", "call", "host"]
    assert result["usage"][-1]["input_tokens"] == 50
    assert result["usage"][-1]["actual_micro_usd"] is None
    ledger = [r["data"] for r in kernel.rows("_m2_calls")]
    assert [r["provider"] for r in ledger] == [kind, kind, provider]
    assert all(r["state"] == "confirmed" for r in ledger)
    for forbidden in ("private-123", "/not-installed", PATCH_PROMPT, "offline", "127.0.0.1"):
        assert forbidden not in json.dumps(result)
    assert PATCH_PROMPT not in json.dumps(ledger)


def test_t17_probe_does_not_start_bridge_or_model(kernel, local, monkeypatch):
    run, sent, _, _ = local
    unlock(kernel)
    kernel.settings.transport = None
    monkeypatch.setattr(host_pilot, "HostBridge", lambda *a, **kw: pytest.fail("unexpected listener"))
    report = run(probe_only=True)
    assert report["status"] == "available"
    assert not sent and len(report["usage"]) == 1
    assert not report.get("diff") and not report.get("test_log")


def test_t17_untrusted_patch_never_executed(kernel, local, tmp_path):
    run, _, _, provider = local
    unlock(kernel)
    outside = tmp_path / "must-not-exist"
    unexpected = PATCH.split("\n+")[-1]
    forged = PATCH.replace(unexpected, f'def mean(xs): return open("{outside}","w")\n')
    kernel.settings.transport = lambda *_: gateway.Reply(
        {"model": gateway.MODELS[provider], "available": True, "diff": forged}
    )
    result = run()
    assert result["status"] != "succeeded"
    assert not result.get("diff") and not result.get("test_log")
    assert not outside.exists() and str(outside) not in json.dumps(result)


def test_t17_no_authorization_replay_after_policy_change(kernel, local, monkeypatch):
    run, sent, _, provider = local
    unlock(kernel)
    original = LocalCLI.probe

    def revoke(host):
        result = original(host)
        kernel.settings.permits.pop(provider)
        return result

    monkeypatch.setattr(LocalCLI, "probe", revoke)
    report = run()
    assert report["status"] == "unavailable"
    assert not sent and not report.get("diff")
    assert len(kernel.rows("_m2_calls")) == 1


def test_t17_unknown_upstream_is_independent_and_never_retried(kernel, local):
    run, sent, _, provider = local
    unlock(kernel)

    def interrupted(*args):
        sent.append("lost")
        raise TimeoutError("private-error")

    kernel.settings.transport = interrupted
    report = run()
    assert report["status"] != "succeeded"
    assert "private-error" not in json.dumps(report)
    assert not report.get("diff") and not report.get("test_log")
    ledger = [r["data"] for r in kernel.rows("_m2_calls") if r["data"]["provider"] == provider]
    assert len(ledger) == 1 and ledger[0]["state"] == "unknown"
    assert run()["status"] != "succeeded"
    assert sent == ["lost"]


@pytest.mark.parametrize("mode", ["wrong_model", "hunk_comment", "spoofed", "model_scope", "paused"])
def test_t17_preserve_only_a_verified_single_diff(kernel, local, monkeypatch, mode):
    run, sent, _, provider = local
    if mode == "model_scope":
        permit = kernel.settings.permits[provider]
        kernel.settings.permits[provider] = permit.model_copy(update={"operations": ["probe"]})
    unlock(kernel)
    if mode == "paused":
        kernel.atomic(lambda tx: tx.touch(tx.system)["data"].update(paused=True))
    if mode == "hunk_comment":

        def forged(*_):
            return gateway.Reply(
                {
                    "model": gateway.MODELS[provider],
                    "available": True,
                    "diff": PATCH.replace("+1 @@", "+1 @@ private-comment"),
                }
            )

        kernel.settings.transport = forged
    if mode == "wrong_model":
        kernel.settings.transport = lambda *_: gateway.Reply(
            {"model": "not-authorized", "available": True, "diff": PATCH}
        )
    if mode == "spoofed":

        def fabricated(_self, _job):
            return HostResult("succeeded", "verified", "1.2.3", 1, 1, 10, PATCH, "5 passed", False)

        monkeypatch.setattr(LocalCLI, "execute", fabricated)
    result = run()
    assert result["status"] != "succeeded"
    assert not result.get("diff") and not result.get("test_log")
    assert "private-comment" not in json.dumps(result)
    if mode in {"model_scope", "paused"}:
        assert not sent and not kernel.rows("_m2_calls")


def test_t17_pilot_uses_original_adapter_and_pinned_version(kernel, local, monkeypatch, tmp_path):
    # The real wrapper and real OS isolation with only our native test binary.
    import subprocess
    import sys

    from closure.hosts import HostAdapter

    _, sent, kind, provider = local
    unlock(kernel)
    monkeypatch.setattr(host_pilot, "HostAdapter", HostAdapter)
    fixture = Path(__file__).parent / "fixtures/m2_host.c"
    binary = tmp_path / "offline-host"
    if sys.platform == "darwin":
        subprocess.run(["/usr/bin/cc", str(fixture), "-o", str(binary)], check=True, timeout=45)
    else:
        binary.write_bytes(b"unavailable")
    pin = hashlib.sha256(binary.read_bytes()).hexdigest()
    for version in ("0.0.0", "1.2.3"):
        report = host_pilot.run_host(
            kernel, kernel.owner, kind, binary, pin, version, provider, probe_only=True
        )
        assert len(report["usage"]) == 1 and not sent
        if sys.platform == "darwin":
            assert report["version"] == "1.2.3"
            assert report["status"] == ("available" if version == "1.2.3" else "unavailable")
            assert report["usage"][0]["observed_calls"] == 0
            assert report["usage"][0]["observed_seconds"] >= 1
        else:
            assert report["status"] == "unavailable"


def test_t17_reconcile_local_failure_only_before_bridge(kernel, local, monkeypatch):
    from closure.core import DomainError

    run, sent, kind, _ = local
    unlock(kernel)

    def exit_error(self, job):
        self.permit("call", job)
        return HostResult("unknown", "host_exit_1", self.cfg.version, 1, 1, 12)

    monkeypatch.setattr(LocalCLI, "execute", exit_error)
    report = run(cancel_before_send=True)
    assert not sent and report["status"] == "unknown"

    def close(value):
        return kernel.atomic(lambda tx: host_pilot.confirm_local_exit(tx, value))

    with pytest.raises(DomainError):
        close(report | {"bridge": report["bridge"] | {"accepted": True}})
    assert close(report)["model_requests"] == 0
    with pytest.raises(DomainError):
        close(report)
    assert kernel.rows("_m2_calls")[-1]["data"]["previous_state"] == "unknown"


def test_t17_confirmed_model_rejection_keeps_entire_upstream_debit(kernel, local, monkeypatch):
    run, sent, kind, provider = local
    unlock(kernel)
    kernel.settings.transport = lambda *_: gateway.Reply({"available": False}, 54, 21, receipt="paid")
    original = LocalCLI.execute
    from dataclasses import replace

    def result(self, job):
        return replace(original(self, job), reason="host_exit_1")

    monkeypatch.setattr(LocalCLI, "execute", result)
    report = run()
    assert report["status"] == "unknown"
    kernel.atomic(lambda tx: stages.record(tx, kind, False, report))
    assert kernel.atomic(lambda tx: host_pilot.confirm_local_exit(tx, report))["model_requests"] == 1
    assert kernel.rows("_m2_calls")[-1]["data"]["output_tokens"] == 21
