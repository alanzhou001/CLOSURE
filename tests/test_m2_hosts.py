"""T17 offline acceptance. No installed coding agent, user account or model is invoked."""

import hashlib
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest
from closure.hosts import HostAdapter, HostConfig, HostJob, _session_id


def verify(sources):
    if sources["src/demo.txt"] not in {"new\n", "continued\n"}:
        raise ValueError
    return "1 passed\n"


JOB = HostJob("edit", {"src/demo.txt": "old\n"}, "grant-v1", "policy-v2", "manifest-A", 3)


@pytest.fixture(scope="module")
def binary(tmp_path_factory):
    target = tmp_path_factory.mktemp("offline-host") / "host"
    if sys.platform == "darwin":
        source = Path(__file__).parent / "fixtures/m2_host.c"
        subprocess.run(
            ["/usr/bin/cc", "-Wall", "-Werror", str(source), "-o", str(target)], check=True, timeout=45
        )
    else:
        target.write_bytes(b"must never run")
        target.chmod(0o700)
    return target


@pytest.fixture(params=["codex", "claude"])
def config(request, binary):
    return HostConfig(
        request.param,
        binary,
        hashlib.sha256(binary.read_bytes()).hexdigest(),
        "1.2.3",
        "example-model",
        "test-local",
        4,
    )


def allow(operation, manifest):
    assert operation in {"probe", "call", "resume"}


def test_t17_no_authority_or_unproved_isolation(config, monkeypatch):
    def forbid(*args, **kwargs):
        pytest.fail("unexpected process")

    monkeypatch.setattr(subprocess, "Popen", forbid)
    with HostAdapter(config) as host:
        assert host.probe().status == "unavailable"
        assert host.execute(JOB).calls == 0
        assert not host.cancel()
    with HostAdapter(config, lambda *_: False) as host:
        assert host.probe().status == "unavailable"
    monkeypatch.setattr(sys, "platform", "linux")
    with HostAdapter(config, allow) as host:
        assert host.probe().status == "unavailable"
        assert host.execute(JOB).status == "unavailable"


def test_t17_reject_before_running_untrusted_input(config):
    for field, value in [
        ("kind", "other"),
        ("model", "-unknown"),
        ("model", "bad\narg"),
        ("endpoint_port", 0),
        ("endpoint_port", "1234"),
        ("endpoint_port", 65536),
        ("endpoint_port", True),
        ("version", "2.3.4 --allow"),
        ("revision", 0),
        ("sha256", "0" * 64),
    ]:
        with HostAdapter(replace(config, **{field: value}), allow) as host:
            assert host.probe().status == "unavailable"


def test_t17_protocol_is_strict_even_off_mac(config):
    uid = "00000000-0000-4000-8000-000000000041"
    codex = (
        f'{{"type":"thread.started","thread_id":"{uid}"}}\n'
        '{"type":"turn.started"}\n{"type":"turn.completed"}\n'
    ).encode()
    claude = (f'{{"type":"result","is_error":false,"subtype":"success","session_id":"{uid}"}}').encode()
    good, bad = (codex, claude) if config.kind == "codex" else (claude, codex)
    assert _session_id(config.kind, good) == uid
    for data in [
        bad,
        b"",
        good + good,
        good.replace(uid.encode(), b"--last"),
        b"null",
        b"\xff",
        b'{"type":"turn.failed"}\n' + good,
        good + b"\n{}",
        b'{"type":"result","type":"success"}',
        good.replace(b'{"type"', b'{"n":NaN,"type"', 1),
    ]:
        with pytest.raises(ValueError):
            _session_id(config.kind, data)


def test_t17_isolated_edit_and_private_session(config, monkeypatch, tmp_path):
    receipts = []

    def authorize(op, manifest):
        receipts.append((op, manifest))

    monkeypatch.setenv("CLOSURE_FAKE_SECRET", "never-forward")
    monkeypatch.setenv("HTTPS_PROXY", "never-forward")
    private = tmp_path / "outside"
    private.write_text("blocked\n")
    job = replace(JOB, prompt="guard " + str(private))
    before = dict(job.files)
    with HostAdapter(config, authorize, verify=verify) as host:
        assert host.execute(job).calls == 0
        probe = host.probe()
        if sys.platform != "darwin":
            assert probe.status == "unavailable"
            return
        assert probe.status == "available" and probe.version == config.version
        result = host.execute(job)
        assert result.status == "succeeded", result.reason
        assert "+new" in result.diff and "-old" in result.diff
        assert result.test_log == "1 passed\n"
        assert private.read_text() == "blocked\n" and job.files == before
        assert result.calls == 1 and 1 <= result.seconds <= 3
        assert result.resumable and "never-forward" not in repr(result)
        assert "private-host-text" not in repr(result)
        again = host.execute(replace(job, prompt="resume"), resume=True)
        assert again.status == "succeeded" and again.resumable
        assert "+continued" in again.diff
        assert [i[0] for i in receipts] == ["probe", "call", "resume"]
        assert receipts[0][1]["calls"] == 0 and receipts[1][1]["calls"] == 1
        assert receipts[-1][1]["seconds"] == job.timeout_seconds
        assert str(private) not in repr(receipts)
        assert receipts[1][1]["files_sha256"] == receipts[-1][1]["files_sha256"]
        assert receipts[1][1]["prompt_sha256"] != receipts[-1][1]["prompt_sha256"]
        assert "00000000-0000-4000-8000-000000000041" not in repr(receipts)
    assert host.execute(job, resume=True).status == "unavailable"


def test_t17_denies_unbound_or_expired_resume(config):
    with HostAdapter(config, allow) as host:
        probe = host.probe()
        assert host.execute(JOB, resume=True).calls == 0
        if sys.platform != "darwin":
            assert probe.status == "unavailable"
            return
        for altered in [
            replace(JOB, inputs="B"),
            replace(JOB, files={"src/demo.txt": "new\n"}),
            replace(JOB, grant="v2"),
            replace(JOB, policy="changed"),
        ]:
            assert host.execute(JOB).status == "succeeded"
            result = host.execute(altered, resume=True)
            assert result.status == "unavailable" and result.calls == 0
            assert host.execute(JOB, resume=True).calls == 0
        assert host.execute(JOB).status == "succeeded"
        assert host.execute(replace(JOB, prompt="drift"), resume=True).status == "unknown"
        assert host.execute(JOB, resume=True).calls == 0


def test_t17_invalid_paths_and_prompt_never_launch(config):
    records = []
    with HostAdapter(config, lambda op, _: records.append(op)) as host:
        host.probe()
        for relative in (
            "../outside",
            "/private",
            "x/../f",
            "a//b",
            "a/./b",
            "a\\b",
            "a\nb",
            ".git/config",
            ".env",
            "foo/.claude/settings.json",
            "-flag",
            "test.log",
        ):
            assert host.execute(replace(JOB, files={relative: "x"})).calls == 0
        for altered in [
            replace(JOB, timeout_seconds=0),
            replace(JOB, timeout_seconds=True),
            replace(JOB, files={"a": "a", "A": "b"}),
            replace(JOB, files={"a": "a", "a/b": "b"}),
            replace(JOB, files={"a": "x\x00"}),
            replace(JOB, files={"a": "x" * 2_000_000}),
            replace(JOB, prompt=""),
            replace(JOB, grant=""),
        ]:
            assert host.execute(altered).status == "unavailable"
        assert not set(records).intersection(("call", "resume"))


def test_t17_nonzero_signal_malformed_oversize_links_and_timeout(config):
    with HostAdapter(config, allow) as host:
        if sys.platform != "darwin":
            assert host.probe().status == "unavailable"
            return
        assert host.probe().status == "available"
        for prompt in (
            "exit",
            "crash",
            "malformed",
            "overflow",
            "link",
            "tool",
            "extra",
            "late",
            "authentication",
        ):
            result = host.execute(replace(JOB, prompt=prompt, timeout_seconds=1))
            assert result.status == (
                "timeout"
                if prompt == "late"
                else "unavailable"
                if prompt == "authentication"
                else "unknown"
            ), (prompt, result)
            assert result.calls == 1 and not result.resumable
            assert result.seconds == 1
            assert not result.diff and not result.test_log
            assert "private-host-text" not in repr(result)
            assert host.execute(JOB, resume=True).calls == 0


def test_t17_cancel_revocation_and_authorization_loss(config):
    permitted = threading.Event()
    permitted.set()

    def authorize(op, manifest):
        if op == "resume":
            raise PermissionError("private-host-text")

    with HostAdapter(config, authorize, active=permitted.is_set) as host:
        if sys.platform != "darwin":
            assert host.probe().status == "unavailable"
            return
        assert host.probe().status == "available"
        assert host.execute(JOB).status == "succeeded"
        denied = host.execute(JOB, resume=True)
        assert (
            denied.status == "unavailable"
            and denied.calls == 0
            and "private-host-text" not in repr(denied)
        )
        with ThreadPoolExecutor(1) as pool:
            for revoked in (False, True):
                future = pool.submit(host.execute, replace(JOB, prompt="late"))
                time.sleep(0.2)
                assert host.execute(JOB).calls == 0
                if revoked:
                    permitted.clear()
                else:
                    assert host.cancel()
                stopped = future.result(timeout=3)
                assert stopped.status == "cancelled" and stopped.calls == 1 and not stopped.diff
                assert not host.cancel()
        assert host.execute(JOB).calls == 0


def test_t17_network_closed_except_one_explicit_local_port(config):
    with socket.socket() as yes, socket.socket() as no:
        for sock in (yes, no):
            sock.bind(("127.0.0.1", 0))
            sock.listen()
            sock.settimeout(0.15)
        port = yes.getsockname()[1]
        other = no.getsockname()[1]
        for allowed in (None, port):
            with HostAdapter(
                replace(
                    config,
                    endpoint_port=allowed,
                    endpoint_nonce="sandbox_nonce_1234" if allowed else "",
                    bridge_token="stub_token53_only1" if allowed else "",
                ),
                allow,
            ) as host:
                probe = host.probe()
                if sys.platform != "darwin":
                    assert probe.status == "unavailable"
                    continue
                assert probe.status == "available"
                check = host.execute(replace(JOB, prompt=f"network {allowed or 0} {other}"))
                assert check.status == "succeeded", check
                if allowed:
                    assert not check.resumable
                    assert host.execute(JOB, resume=True).calls == 0
                with pytest.raises(TimeoutError):
                    no.accept()
                if allowed:
                    connection, _ = yes.accept()
                    connection.close()
                else:
                    with pytest.raises(TimeoutError):
                        yes.accept()


def test_t17_probe_rejects_wrong_version_and_refuses_stale_authority(config, monkeypatch):
    with HostAdapter(replace(config, version="1.2.4"), allow) as host:
        result = host.probe()
        assert result.status == "unavailable"
        if sys.platform == "darwin":
            assert result.version == "1.2.3"
        assert host.execute(JOB).calls == 0
    with HostAdapter(config, allow) as host:
        if sys.platform == "darwin":
            assert host.probe().status == "available"
            now = time.monotonic()
            monkeypatch.setattr(time, "monotonic", lambda: now + 3600)
        assert host.execute(JOB).calls == 0


def test_t17_strict_patch_validation(config):
    from closure.hosts import apply_patch

    valid = "--- a/src/demo.txt\n+++ b/src/demo.txt\n@@ -1 +1 @@\n-old\n+new\n"
    assert apply_patch(JOB.files, valid) == {"src/demo.txt": "new\n"}
    for malformed in [
        valid + valid,
        valid.replace("old", "wrong"),
        valid.replace("+1", "+2"),
        valid.replace("src/demo.txt", "../outer"),
        valid.replace("b/src/demo.txt", "b/other"),
        "do it\n" + valid,
        valid + "ignored\n",
        valid.replace("+new", "+old"),
        valid.replace("+new", "+x\x00y"),
    ]:
        with pytest.raises(ValueError):
            apply_patch(JOB.files, malformed)


def test_t17_host_cannot_forge_test_result(config):
    def reject(files):
        raise ValueError("private-host-text")

    with HostAdapter(config, allow, verify=reject) as host:
        if sys.platform == "darwin":
            assert host.probe().status == "available"
            result = host.execute(JOB)
            assert result.status == "failed"
            assert not result.diff and not result.test_log and not result.resumable
            assert "private-host-text" not in repr(result)
        else:
            assert host.probe().status == "unavailable"


def test_t17_command_contract_and_secrets_are_private(config):
    from closure.hosts import _command, _Stop

    cfg = replace(
        config,
        endpoint_port=18181,
        endpoint_nonce="nonce_in_unit_test_01",
        bridge_token="unit_test_token_09",
    )
    assert cfg.bridge_token not in repr(cfg) and cfg.endpoint_nonce not in repr(cfg)
    root = Path("/private/tmp/closure-host-test")
    for action in ("version", "help", "call", "resume"):
        sid = "00000000-0000-4000-8000-000000000041" if action == "resume" else None
        if sid:
            with pytest.raises(_Stop):
                _command(cfg, root, action, sid)
            argv, _ = _command(config, root, action, sid)
            assert argv.count(sid) == 1
            continue
        argv, env = _command(cfg, root, action, sid)
        assert argv[:2] == ["/usr/bin/sandbox-exec", "-p"]
        assert "(deny default)" in argv[2]
        assert not any(
            x in env for x in ("HTTPS_PROXY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "SSH_AUTH_SOCK")
        )
        assert str(root / "private") == env["HOME"]
        assert cfg.bridge_token not in str(argv)
        if action in ("version", "help"):
            assert cfg.bridge_token not in str(env)
            assert "network-outbound" not in argv[2]
            continue
        assert argv[2].count("network-outbound") == 1 and "localhost:18181" in argv[2]
        assert cfg.endpoint_nonce in str(argv) + str(env)
        if cfg.kind == "codex":
            assert "--oss" not in argv and 'model_providers.closure_gateway.wire_api="responses"' in argv
            assert "features.shell_tool=false" in argv and "read-only" in argv
        else:
            assert "--bare" in argv and argv[argv.index("--tools") + 1] == ""
            assert "dontAsk" in argv and "--strict-mcp-config" in argv
            assert "--no-session-persistence" in argv


def test_t17_manifest_restrictions_and_untrusted_executables(config, tmp_path, monkeypatch):
    def forbid(*args, **kwargs):
        pytest.fail("unexpected process")

    monkeypatch.setattr(subprocess, "Popen", forbid)
    link = tmp_path / "link"
    link.symlink_to(config.executable)
    data = config.executable.read_bytes()
    unsafe = tmp_path / "permissive"
    unsafe.write_bytes(data)
    unsafe.chmod(0o777)
    script = tmp_path / "script"
    script.write_text("#!/bin/sh\nexit 0\n")
    script.chmod(0o700)
    for candidate in (
        replace(config, executable=link),
        replace(config, executable=unsafe),
        replace(config, executable=script, sha256=hashlib.sha256(script.read_bytes()).hexdigest()),
        replace(config, provider="other"),
        replace(config, endpoint_port=38001),
        replace(
            config, endpoint_port=38001, endpoint_nonce="relative/endpoint/path", bridge_token="x" * 20
        ),
        replace(config, endpoint_port=38001, endpoint_nonce="n" * 20, bridge_token="sk-" + "x" * 20),
    ):
        with HostAdapter(candidate, allow) as host:
            assert host.probe().status == "unavailable"


def test_t17_local_ollama_provider_only_on_one_loopback(config):
    from closure.hosts import _command

    with socket.socket() as yes, socket.socket() as no:
        for listener in (yes, no):
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            listener.settimeout(0.2)
        port = yes.getsockname()[1]
        cfg = replace(config, provider="ollama", endpoint_port=port)
        with HostAdapter(cfg, allow) as host:
            result = host.probe()
            if config.kind == "claude" or sys.platform != "darwin":
                assert result.status == "unavailable"
            else:
                assert result.status == "available"
                run = host.execute(replace(JOB, prompt=f"ollama {port} {no.getsockname()[1]}"))
                assert run.status == "succeeded"
                conn, _ = yes.accept()
                conn.close()
                with pytest.raises(TimeoutError):
                    no.accept()
        if config.kind == "codex":
            argv, env = _command(cfg, Path("/private/tmp/closure-host-test"), "call", None)
            assert "--oss" in argv and "ollama" in argv
            assert env["CODEX_OSS_BASE_URL"] == f"http://127.0.0.1:{port}/v1"
            assert cfg.bridge_token == "" and "CLOSURE_BRIDGE_TOKEN" not in env


def test_t17_does_not_export_nonce_or_token(config):
    cfg = replace(
        config,
        endpoint_port=34567,
        endpoint_nonce="test_nonce_unsafe012",
        bridge_token="test_credential_123",
    )
    with HostAdapter(cfg, allow, verify=lambda files: cfg.endpoint_nonce) as host:
        if sys.platform != "darwin":
            assert host.probe().status == "unavailable"
            return
        assert host.probe().status == "available"
        for prompt, reason in [("echo_token", "secret_in_output"), ("edit", "verification_failed")]:
            result = host.execute(replace(JOB, prompt=prompt))
            assert result.reason == reason and result.calls == 1
            assert not result.diff and not result.test_log
            assert not result.resumable


def test_t17_bundle_copy_is_limited_to_the_signed_envelope(tmp_path):
    from closure.hosts import _BUNDLED_CODEX, _command, _copy_native

    source = tmp_path / "source" / _BUNDLED_CODEX
    source.parent.mkdir(parents=True)
    source.write_bytes(bytes.fromhex("cffaedfe") + b"offline copy test")
    pin = hashlib.sha256(source.read_bytes()).hexdigest()
    contents = source.parent.parent
    companions = (
        "Info.plist",
        "embedded.provisionprofile",
        "CodeResources",
        "_CodeSignature/CodeResources",
    )
    (contents / "_CodeSignature").mkdir()
    for name in companions:
        (contents / name).write_text("fixture")
    extra = contents / "unlisted"
    extra.write_text("not copied")
    config = HostConfig("codex", source, pin, "1.2.3", "fixture", "test", 1)
    dest = tmp_path / "isolated" / _BUNDLED_CODEX
    _copy_native(config, dest)
    assert dest.read_bytes() == source.read_bytes()
    assert not (dest.parent.parent / "unlisted").exists()
    for name in companions:
        companion = dest.parent.parent / name
        assert companion.read_text() == "fixture" and companion.stat().st_mode & 0o222 == 0
    argv, _ = _command(config, Path("/private/tmp/closure-host-test"), "version", None)
    assert str(source) not in str(argv) and "network-outbound" not in argv[2]
    assert "(subpath " + '"' + str(contents) not in argv[2]
    path = contents / "CodeResources"
    path.unlink()
    path.symlink_to(extra)
    with pytest.raises(OSError):
        _copy_native(config, tmp_path / "unsafe" / _BUNDLED_CODEX)


def test_t17_managed_preferences_and_scratch_space_are_narrow(config):
    from closure.hosts import _command

    root = Path("/private/tmp/closure-host-test")
    for op in ("version", "help", "call"):
        argv, env = _command(config, root, op, None)
        profile = argv[2]
        assert "network-outbound" not in profile
        assert "/Users/" not in profile
        assert "user-preference-write" not in profile
        assert "kCFPreferencesAnyApplication" not in profile
        assert "process-fork" not in profile
        if config.kind == "codex" and op == "call":
            assert env["CFFIXED_USER_HOME"] == env["HOME"]
            assert profile.count("preference-domain") == 1
            assert '(preference-domain "com.openai.codex")' in profile
            assert profile.count("ipc-posix-name") == 2 and profile.count("global-name") == 2
            assert '(subpath "/etc")' not in profile
        else:
            assert "cfprefsd" not in profile and "preference-domain" not in profile
        if config.kind == "claude":
            assert env["CLAUDE_CODE_TMPDIR"] == str(root / "private" / "tmp")


def test_t17_only_the_exact_dated_model_warning_is_accepted():
    import json

    from closure.hosts import _message

    uid = "00000000-0000-4000-8000-000000000041"
    model = "dated-2026-01-01"
    warning = {
        "type": "item.completed",
        "item": {
            "type": "error",
            "id": "item_0",
            "severity": "warning",
            "message": f"Model metadata for `{model}` not found. Defaulting to fallback metadata; this can degrade performance and cause issues.",
        },
    }
    rows = [
        {"type": "thread.started", "thread_id": uid},
        warning,
        {"type": "turn.started"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "only answer"}},
        {"type": "turn.completed"},
    ]

    def raw(items):
        return "\n".join(json.dumps(item) for item in items).encode()

    assert _message("codex", raw(rows), model) == (uid, "only answer\n")
    for invalid in [
        raw(rows[:1] + [warning] + rows[1:]),
        raw(rows).replace(b"warning", b"error"),
        raw(rows).replace(b"Model metadata", b"Other failure"),
        raw(rows).replace(model.encode(), b"other"),
    ]:
        with pytest.raises(ValueError):
            _message("codex", invalid, model)
