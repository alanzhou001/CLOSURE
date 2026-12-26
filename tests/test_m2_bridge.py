"""T17 offline HTTP protocol checks. No model, CLI, or non-loopback client."""

import http.client
import json
import re
import socket
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from closure.providers import PATCH_PROMPT as PROMPT

PATCH = "--- a/mean.py\n+++ b/mean.py\n@@ -1 +1 @@\n-def mean(xs): return sum(xs) // len(xs)\n+def mean(xs): return sum(xs) / len(xs)\n"
PRIVATE = "HOST_INTERNAL_DO_NOT_FORWARD"
MODEL = {"claude": "claude-sonnet-4-6", "codex": "gpt-5.4-nano-2026-03-17"}
REAL = {"claude": "deepseek-flash", "codex": MODEL["codex"]}


def _request(host, stream=False, prompt=PROMPT):
    if host == "codex":
        return {
            "input": [
                {"role": "developer", "content": [{"type": "input_text", "text": PRIVATE}]},
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "input_text",
                            "text": "<environment_context>" + PRIVATE + "</environment_context>",
                        }
                    ],
                },
                {"type": "message", "role": "user", "content": [{"type": "input_text", "text": prompt}]},
            ],
            "instructions": PRIVATE,
            "tools": [{"type": "function", "name": "read_file", "description": PRIVATE}],
            "model": MODEL[host],
            "stream": stream,
        }
    return {
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "<system-reminder>" + PRIVATE + "</system-reminder>"},
                    {"type": "text", "text": prompt, "cache_control": {"type": "ephemeral"}},
                ],
            }
        ],
        "model": MODEL[host],
        "stream": stream,
        "system": [{"type": "text", "text": PRIVATE}],
        "tools": [{"name": "cmd", "description": PRIVATE}],
        "max_tokens": 2048,
    }


def _send(
    bridge, host, body, *, token=None, path=None, method="POST", headers=None, auth="Authorization"
):
    suffix = "/v1/messages?beta=true" if host == "claude" else "/v1/responses"
    uri = path or "/" + bridge.nonce + suffix
    token = bridge.token if token is None else token
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    fields = {
        "Content-Type": "application/json",
        auth: ("Bearer " if auth == "Authorization" else "") + token,
    }
    conn = http.client.HTTPConnection("127.0.0.1", bridge.port, timeout=5)
    try:
        conn.request(method, uri, data, fields | (headers or {}))
        resp = conn.getresponse()
        return resp.status, resp.headers, resp.read()
    finally:
        conn.close()


@pytest.mark.parametrize("host", ["codex", "claude"])
@pytest.mark.parametrize("stream", [True, False])
def test_t17_local_single_use_exact_source_and_protocol(host, stream, capsys):
    from closure.host_bridge import HostBridge

    seen = []

    def send(payload):
        assert payload is PROMPT
        seen.append(payload)
        return PATCH

    with HostBridge(host, PROMPT, send, model=MODEL[host], upstream_model=REAL[host]) as bridge:
        assert bridge.base_url == f"http://127.0.0.1:{bridge.port}/{bridge.nonce}"
        assert bridge.nonce != bridge.token
        assert all(re.fullmatch(r"[a-zA-Z0-9_-]{16,128}", v) for v in [bridge.nonce, bridge.token])
        request = _request(host, stream)
        status, headers, raw = _send(
            bridge,
            host,
            request,
            auth="x-api-key" if host == "claude" and not stream else "Authorization",
        )
        assert status == 200 and headers["X-Closure-Source"] == "local_protocol_bridge"
        assert "no-store" in headers["Cache-Control"]
        assert headers.get("Access-Control-Allow-Origin") is None
        assert _send(bridge, host, request)[0] == 409
        assert seen == [PROMPT]
        assert not any(
            k.encode() in raw
            for k in (PRIVATE, bridge.nonce, bridge.token, "input_tokens", "output_tokens", "cost")
        )
        if stream:
            assert headers.get_content_type() == "text/event-stream"
            frames = raw.decode().strip().split("\n\n")
            events = []
            for frame in frames:
                kind, line = frame.splitlines()
                event = json.loads(line.removeprefix("data: "))
                assert kind == "event: " + event["type"]
                events.append(event)
            types = [e["type"] for e in events]
            if host == "codex":
                assert types == [
                    "response.created",
                    "response.in_progress",
                    "response.output_item.added",
                    "response.content_part.added",
                    "response.output_text.delta",
                    "response.output_text.done",
                    "response.content_part.done",
                    "response.output_item.done",
                    "response.completed",
                ]
                assert [e["sequence_number"] for e in events] == list(range(len(events)))
                assert events[4]["delta"] == events[5]["text"] == PATCH
                assert events[7]["item"] == events[-1]["response"]["output"][0]
                assert events[-1]["response"]["status"] == "completed"
                assert events[-1]["response"]["model"] == REAL[host]
            else:
                assert types == [
                    "message_start",
                    "content_block_start",
                    "content_block_delta",
                    "content_block_stop",
                    "message_delta",
                    "message_stop",
                ]
                assert events[0]["message"]["model"] == REAL[host]
                assert events[2]["delta"] == {"type": "text_delta", "text": PATCH}
                assert events[-2]["delta"]["stop_reason"] == "end_turn"
        else:
            assert headers.get_content_type() == "application/json"
            message = json.loads(raw)
            assert message["model"] == REAL[host]
            if host == "codex":
                assert message["object"] == "response" and message["status"] == "completed"
                assert message["output"][0]["content"][0]["text"] == PATCH
            else:
                assert message["type"] == "message" and message["role"] == "assistant"
                assert message["stop_reason"] == "end_turn" and message["content"] == [
                    {"type": "text", "text": PATCH}
                ]
    report = bridge.report()
    assert report["source"] == "local_protocol_bridge" and report["metering"] == "upstream_only"
    assert (
        report["streamed"] == stream
        and report["completed"]
        and report["accepted"]
        and report["error"] is None
    )
    assert all(
        value not in repr(report) + str(capsys.readouterr())
        for value in (PRIVATE, bridge.token, bridge.nonce, PROMPT)
    )
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", bridge.port), timeout=0.5)
    with pytest.raises(RuntimeError), bridge:
        pass


@pytest.mark.parametrize("host", ["codex", "claude"])
def test_t17_bridge_blocks_unknown_routes_auth_host_and_smuggling(host):
    from closure.host_bridge import HostBridge

    with HostBridge(
        host, PROMPT, lambda *_: pytest.fail("unauthorized call"), model=MODEL[host]
    ) as bridge:
        for overrides in [
            {"path": "/v1/responses"},
            {"path": "/" + bridge.nonce + "/v1/other"},
            {"path": "http://example.invalid/" + bridge.nonce + "/v1/responses"},
            {"token": "invalid"},
            {"token": ""},
            {"headers": {"x-api-key": bridge.token}},
            {"headers": {"Host": "localhost"}},
            {"headers": {"Origin": "https://example.invalid"}},
            {"headers": {"X-Forwarded-Host": "example.invalid"}},
            {"headers": {"Content-Encoding": "gzip"}},
            {"headers": {"Content-Type": "text/plain"}},
            {"headers": {"Transfer-Encoding": "chunked"}},
            {"headers": {"Content-Length": "2000001"}},
            {"method": "GET"},
            {"method": "CONNECT"},
        ]:
            status, _, raw = _send(bridge, host, _request(host), **overrides)
            assert 400 <= status < 500
            assert PRIVATE.encode() not in raw and bridge.nonce.encode() not in raw
        other = "codex" if host == "claude" else "claude"
        assert _send(bridge, other, _request(other))[0] != 200
        assert not bridge.report()["accepted"]


@pytest.mark.parametrize("host", ["codex", "claude"])
def test_t17_prompt_in_system_substring_history_and_callback_never_authorize(host):
    from closure.host_bridge import HostBridge

    valid = _request(host)
    field = "input" if host == "codex" else "messages"
    with HostBridge(host, PROMPT, lambda *_: pytest.fail("wrong prompt"), model=MODEL[host]) as bridge:
        for body in [
            _request(host, prompt="prefix " + PROMPT),
            _request(host, prompt=PROMPT + "\n"),
            _request(host, prompt=PRIVATE) | {"instructions": PROMPT, "system": PROMPT},
            valid | {"model": "other"},
            valid | {"stream": 1},
            valid | {"previous_response_id": "old"},
            valid | {field: valid[field] * 2},
            valid | {field: [{"role": "assistant", "content": PROMPT}]},
            valid | {field: [{"role": "user", "content": [{"type": "tool_result", "text": PROMPT}]}]},
            valid | {field: [{"role": "user", "content": PROMPT}, {"role": "user", "content": PRIVATE}]},
            valid
            | {field: [{"role": "assistant", "content": PRIVATE}, {"role": "user", "content": PROMPT}]},
            b'{"bad":NaN}',
            b"\xff",
            b'{"stream":true,' + json.dumps(valid).encode()[1:],
        ]:
            assert _send(bridge, host, body)[0] == 400
        assert not bridge.report()["accepted"]


@pytest.mark.parametrize(
    "invalid",
    [
        None,
        "not a patch",
        "\x60\x60\x60diff\n" + PATCH + "\x60\x60\x60",
        PATCH.replace("mean.py", "../a"),
        PATCH.replace("+++ b/mean.py", "+++ b/other.py"),
        PATCH + PATCH,
        PATCH + "\0",
    ],
)
def test_t17_callback_errors_and_invalid_patch_burn_only_use(invalid):
    from closure.host_bridge import HostBridge

    def send(_):
        if invalid is None:
            raise RuntimeError(PRIVATE)
        return invalid

    with HostBridge("claude", PROMPT, send, model=MODEL["claude"]) as bridge:
        status, _, raw = _send(bridge, "claude", _request("claude", True))
        assert status == 502 and PRIVATE.encode() not in raw
        assert _send(bridge, "claude", _request("claude"))[0] == 409
        report = bridge.report()
        assert (
            report["accepted"]
            and not report["completed"]
            and report["error"]
            and PRIVATE not in repr(report)
        )


def test_t17_concurrent_reuse_and_cross_instance_rejected():
    from closure.host_bridge import HostBridge

    seen = []
    entered = threading.Event()
    release = threading.Event()

    def send(payload):
        seen.append(payload)
        entered.set()
        release.wait(timeout=3)
        return PATCH

    with (
        HostBridge("codex", PROMPT, send, model=MODEL["codex"]) as first,
        HostBridge("codex", PROMPT, send, model=MODEL["codex"]) as second,
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        assert first.port != second.port and first.nonce != second.nonce and first.token != second.token
        job = pool.submit(_send, first, "codex", _request("codex"))
        assert entered.wait(timeout=2)
        try:
            assert _send(first, "codex", _request("codex"))[0] == 409
            assert _send(second, "codex", _request("codex"), token=first.token)[0] != 200
            assert (
                _send(second, "codex", _request("codex"), path="/" + first.nonce + "/v1/responses")[0]
                != 200
            )
        finally:
            release.set()
        assert job.result()[0] == 200
    assert seen == [PROMPT] and not second.report()["accepted"]


@pytest.mark.parametrize("host", ["codex", "claude"])
def test_t17_unauthorized_caller_cannot_register_another_prompt_or_upstream(host):
    from closure.host_bridge import HostBridge

    with pytest.raises(ValueError):
        HostBridge(host, PRIVATE, lambda _: PATCH)
    with pytest.raises(ValueError):
        HostBridge(host, PROMPT, lambda _: PATCH, upstream_model="arbitrary")
    with pytest.raises(ValueError):
        HostBridge(host, PROMPT, lambda _: PATCH, model="bad\nhost")
    with pytest.raises(ValueError):
        HostBridge("remote", PROMPT, lambda _: PATCH)


def test_t17_host_bridge_avoids_dns_and_reports_failure_without_request(monkeypatch):
    from closure.host_bridge import HostBridge

    monkeypatch.setattr(socket, "getfqdn", lambda *_: pytest.fail("no DNS for the loopback listener"))
    with HostBridge("codex", PROMPT, lambda _: PATCH) as bridge:
        assert _send(bridge, "codex", _request("codex", prompt=PRIVATE))[0] == 400
        assert bridge.report()["error"] == "prompt_rejected"
        assert _send(bridge, "codex", _request("codex"))[0] == 200
    assert bridge.report()["error"] is None


def test_t17_shutdown_while_gateway_pending_never_serves_late_answer():
    from closure.host_bridge import HostBridge

    entered = threading.Event()
    release = threading.Event()

    def send(_):
        entered.set()
        release.wait(timeout=3)
        return PATCH

    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            with HostBridge("codex", PROMPT, send) as bridge:
                job = pool.submit(_send, bridge, "codex", _request("codex"))
                assert entered.wait(timeout=2)
        finally:
            release.set()
        assert job.result()[0] != 200
    report = bridge.report()
    assert report["accepted"] and not report["completed"] and report["error"] == "bridge_closed"
