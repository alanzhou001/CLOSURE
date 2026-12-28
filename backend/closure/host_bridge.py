"""One-use loopback protocol bridge for T17 and controller-sealed engineering jobs.

No model HTTP client lives here. The caller supplies a metered send() capability.
Only the locally installed prompt (never part of the incoming request) can reach it.
"""

import json
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import TCPServer

from .gateway import MODELS
from .hosts import apply_patch
from .providers import PATCH_PROMPT, SOURCE

_SOURCE = "local_protocol_bridge"
_SCHEMA = {"codex": "responses", "claude": "messages"}
_MAX_REQUEST = 1024 * 1024


def _object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _invalid(_):
    raise ValueError


@dataclass(frozen=True)
class BoundJob:
    """Set only by the controller after checking the pinned input and active lease."""

    prompt: str = field(repr=False)
    model: str
    validate: Callable[[str], None] = field(repr=False)


def _exact_prompt(host, body, expected=PATCH_PROMPT):
    codex = host == "codex"
    items = body.get("input" if codex else "messages")
    if codex and isinstance(items, str):
        return items == expected
    if not isinstance(items, list) or not items:
        return False
    users = []
    for item in items:
        if not isinstance(item, dict) or item.get("type", "message") != "message":
            return False
        role = item.get("role")
        if codex and role in ("developer", "system"):
            continue
        if role != "user":
            return False
        blocks = item.get("content")
        if isinstance(blocks, str):
            users.append(blocks)
            continue
        if not isinstance(blocks, list) or not blocks:
            return False
        for block in blocks:
            if (
                not isinstance(block, dict)
                or block.get("type") != ("input_text" if codex else "text")
                or not isinstance(block.get("text"), str)
            ):
                return False
            users.append(block["text"])
    # CLI-provided environment information is discarded. Never concatenate messages,
    # use substring matching, or inspect tools/system prompts for authorization.
    return bool(
        users
        and items[-1]["role"] == "user"
        and users[-1] == expected
        and all(expected not in value for value in users[:-1])
    )


def _stream(events):
    frames = []
    for event in events:
        payload = json.dumps(event, ensure_ascii=True, separators=(",", ":"))
        frames.append("event: " + event["type"] + "\ndata: " + payload + "\n\n")
    return "".join(frames).encode("ascii")


def _responses(text, model, stream):
    now = int(time.time())
    rid = "resp_closure_" + secrets.token_hex(12)
    mid = "msg_closure_" + secrets.token_hex(12)
    part = {"type": "output_text", "text": text, "annotations": [], "logprobs": []}
    item = {"type": "message", "role": "assistant", "status": "completed", "id": mid, "content": [part]}
    result = {
        "id": rid,
        "object": "response",
        "created_at": now,
        "model": model,
        "status": "completed",
        "output": [item],
        "usage": None,
        "error": None,
        "incomplete_details": None,
        "metadata": {"source": _SOURCE, "metering": "upstream_only"},
    }
    if not stream:
        return json.dumps(result).encode("ascii")
    initial = result | {"status": "in_progress", "output": []}
    start = item | {"status": "in_progress", "content": []}
    index = {"item_id": mid, "output_index": 0, "content_index": 0}
    events = [
        {"type": "response.created", "response": initial},
        {"type": "response.in_progress", "response": initial},
        {"type": "response.output_item.added", "output_index": 0, "item": start},
        {"type": "response.content_part.added", **index, "part": part | {"text": ""}},
        {"type": "response.output_text.delta", **index, "delta": text, "logprobs": []},
        {"type": "response.output_text.done", **index, "text": text, "logprobs": []},
        {"type": "response.content_part.done", **index, "part": part},
        {"type": "response.output_item.done", "output_index": 0, "item": item},
        {"type": "response.completed", "response": result},
    ]
    return _stream(e | {"sequence_number": n} for n, e in enumerate(events))


def _messages(text, model, stream):
    part = {"type": "text", "text": text}
    result = {
        "id": "msg_closure_" + secrets.token_hex(12),
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": [part],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {},
    }
    if not stream:
        return json.dumps(result).encode("ascii")
    return _stream(
        [
            {"type": "message_start", "message": result | {"content": [], "stop_reason": None}},
            {"type": "content_block_start", "index": 0, "content_block": part | {"text": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}},
            {"type": "content_block_stop", "index": 0},
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                "usage": {},
            },
            {"type": "message_stop"},
        ]
    )


class _LocalServer(ThreadingHTTPServer):
    allow_reuse_address = False

    def server_bind(self):
        # HTTPServer.server_bind() otherwise tries to reverse-resolve the listener.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address

    def verify_request(self, request, client_address):
        return client_address[0] == "127.0.0.1"

    def handle_error(self, request, client_address):
        # No raw HTTP request or gateway exception may enter the service logs.
        pass


class _Handler(BaseHTTPRequestHandler):
    timeout = 3
    protocol_version = "HTTP/1.1"

    def handle_expect_100(self):
        self.send_error(417)
        return False

    def log_message(self, *args):
        pass

    def send_error(self, code, *args, **kwargs):
        self._reply(405 if code == 501 else code, b'{"error":"bridge_rejected"}')

    def _reply(self, status, payload, stream=False):
        self.close_connection = True
        self.send_response_only(status)
        self.send_header("Content-Type", "text/event-stream" if stream else "application/json")
        self.send_header("X-Closure-Source", _SOURCE)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(payload)

    def _trusted(self, bridge):
        path = f"/{bridge.nonce}/v1/{_SCHEMA[bridge.host]}"
        permitted = [path, path + "?beta=true"] if bridge.host == "claude" else [path]
        if (
            self.path not in permitted
            or self.requestline.split()[1] != self.path
            or self.headers.get_all("Host") != [f"127.0.0.1:{bridge.port}"]
        ):
            return False
        if any(
            name.lower()
            in {
                "origin",
                "forwarded",
                "proxy-authorization",
                "upgrade",
                "expect",
                "transfer-encoding",
                "content-encoding",
            }
            or name.lower().startswith("x-forwarded-")
            for name in self.headers
        ):
            return False
        bearer = self.headers.get_all("Authorization", [])
        keys = self.headers.get_all("x-api-key", [])
        if len(bearer) + len(keys) != 1:
            return False
        if bearer:
            return secrets.compare_digest(bearer[0].encode(), b"Bearer " + bridge.token.encode())
        return bridge.host == "claude" and secrets.compare_digest(keys[0].encode(), bridge.token.encode())

    def _parse(self, bridge):
        sizes = self.headers.get_all("Content-Length", [])
        if (
            len(sizes) != 1
            or not re.fullmatch(r"[0-9]{1,7}", sizes[0])
            or not 0 < int(sizes[0]) <= _MAX_REQUEST
            or len(self.headers.get_all("Content-Type", [])) != 1
            or self.headers.get_content_type() != "application/json"
        ):
            raise ValueError
        data = self.rfile.read(int(sizes[0]))
        if len(data) != int(sizes[0]):
            raise ValueError
        body = json.loads(data.decode("utf-8"), object_pairs_hook=_object, parse_constant=_invalid)
        if (
            not isinstance(body, dict)
            or type(body.get("stream", False)) is not bool
            or body.get("previous_response_id") is not None
            or body.get("conversation") is not None
        ):
            raise ValueError
        if body.get("model") != bridge.model:
            raise LookupError
        if not _exact_prompt(bridge.host, body, bridge._prompt):
            raise PermissionError
        return body.get("stream", False)

    def do_POST(self):
        bridge = self.server.bridge
        if not self._trusted(bridge):
            bridge._rejected("transport_rejected")
            return self.send_error(403)
        try:
            stream = self._parse(bridge)
        except PermissionError:
            bridge._rejected("prompt_rejected")
            return self.send_error(400)
        except LookupError:
            bridge._rejected("model_rejected")
            return self.send_error(400)
        except (ValueError, RecursionError):
            bridge._rejected("body_rejected")
            return self.send_error(400)
        if not bridge._claim(stream):
            return self.send_error(409)
        try:
            text = bridge._send(bridge._prompt)
        except Exception:  # noqa: BLE001 - the gateway may raise exceptions containing credentials
            bridge._failed("gateway_failed")
            return self.send_error(502)
        try:
            if not isinstance(text, str) or bridge.token in text or bridge.nonce in text:
                raise ValueError
            if bridge._job is None:
                apply_patch({"mean.py": SOURCE}, text if text.endswith("\n") else text + "\n")
            elif bridge._job.validate(text) is not None:
                raise ValueError
        except (ValueError, TypeError, KeyError):
            bridge._failed("invalid_patch")
            return self.send_error(502)
        render = _responses if bridge.host == "codex" else _messages
        payload = render(text, bridge.upstream_model, stream)
        with bridge._lock:
            if bridge._closed:
                return self.send_error(409)
            try:
                self._reply(200, payload, stream)
            except OSError:
                bridge._state["error"] = "host_disconnected"
                return
            bridge._state["completed"] = True


class HostBridge:
    """One instance per isolated CLI job. The upstream gateway owns timeout, policy and metering."""

    def __init__(
        self,
        host: str,
        prompt: str,
        send: Callable[[str], str],
        *,
        model: str | None = None,
        upstream_model: str | None = None,
        job: BoundJob | None = None,
    ):
        self._job = job
        expected = PATCH_PROMPT
        allowed = MODELS.values()
        if job is not None:
            from .model_access import CATALOG

            if (
                type(job) is not BoundJob
                or job.model not in CATALOG
                or not callable(job.validate)
                or upstream_model != job.model
                or not job.prompt
                or len(job.prompt.encode()) > 8192
            ):
                raise ValueError("invalid sealed capability")
            expected, allowed = job.prompt, (job.model,)
        self._prompt = expected
        if host not in _SCHEMA or type(prompt) is not str or prompt != expected or not callable(send):
            raise ValueError("unsupported bridge job")
        self.host = host
        self.upstream_model = upstream_model or MODELS["openai" if host == "codex" else "deepseek"]
        self.model = model or self.upstream_model
        if self.upstream_model not in allowed or not re.fullmatch(
            r"[a-zA-Z0-9][a-zA-Z0-9_.:/-]{0,127}", self.model
        ):
            raise ValueError("unsupported model")
        self._send = send
        self._lock = threading.Lock()
        self._server = None
        self._closed = False
        self.nonce = secrets.token_urlsafe(24)
        self.token = secrets.token_urlsafe(32)
        self._state = {
            "host": host,
            "protocol": _SCHEMA[host],
            "accepted": False,
            "completed": False,
            "streamed": False,
            "error": None,
            "metering": "upstream_only",
            "source": _SOURCE,
        }

    def __enter__(self):
        with self._lock:
            if self._server is not None or self._closed:
                raise RuntimeError("bridge already used")
            self._server = _LocalServer(("127.0.0.1", 0), _Handler)
            self._server.bridge = self
            self.port = self._server.server_port
            self.base_url = f"http://127.0.0.1:{self.port}/{self.nonce}"
            self._thread = threading.Thread(target=self._server.serve_forever, args=(0.02,), daemon=True)
            self._thread.start()
        return self

    def __exit__(self, *_):
        with self._lock:
            self._closed = True
            if self._state["accepted"] and not self._state["completed"] and not self._state["error"]:
                self._state["error"] = "bridge_closed"
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()

    def _claim(self, stream):
        with self._lock:
            if self._closed or self._state["accepted"]:
                return False
            self._state.update(accepted=True, streamed=stream, error=None)
            return True

    def _rejected(self, code):
        with self._lock:
            if not self._closed and not self._state["accepted"]:
                self._state["error"] = code

    def _failed(self, code):
        with self._lock:
            if not self._closed:
                self._state["error"] = code

    def report(self):
        with self._lock:
            return dict(self._state)
