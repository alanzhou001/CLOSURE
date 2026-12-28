"""T18 broker transport for a single pinned MCP reader and an approval-only copy simulator."""

import math
import os
import select
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path

import rfc8785

from . import mcp_reader as reader
from .contract import validator
from .core import digest, require

PROTOCOL = "2025-11-25"
SERVER = "closure-m1-reader"
VERSION = "1.0.0"
TOOL = "verify_csv"
TOOL_DIGEST = "378f19d4337fd39630ae17a11ad049f288cc35d7eb8e668fba72ef7a88f7e2c1"
SNAPSHOT_PIN = "577b9733521c55fc97dd770f1eb403651df74c155509c99423704142afdb1fb8"


class MCPError(Exception):
    """Only safe constants cross the broker boundary. 'sent' refers to tools/call."""

    def __init__(self, code, *, sent=False):
        self.code = code
        self.sent = sent
        super().__init__(code)


def prepare(edition="v1") -> dict:
    """No discovery, process or file access. The caller must bind this digest to a live grant."""
    if type(edition) is not str or edition not in ("v1", "v2"):
        raise MCPError("MCP_ARGUMENTS")
    plan = {
        "protocol": PROTOCOL,
        "server": SERVER,
        "tool": TOOL,
        "tool_digest": TOOL_DIGEST,
        "arguments": {"edition": edition},
    }
    return plan | {"plan_digest": digest(plan)}


def _argv():
    return (
        sys.executable,
        "-I",
        "-S",
        "-B",
        "-u",
        str(Path(__file__).with_name("mcp_reader.py").resolve()),
    )


def _open(*, inline=False):
    try:
        return subprocess.Popen(
            _argv() + (("--snapshot",) if inline else ()),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
            close_fds=True,
            start_new_session=True,
            cwd="/",
            env={"LANG": "C", "LC_ALL": "C"},
        )
    except OSError:
        raise MCPError("MCP_START") from None


def _close(proc):
    proc.stdin.close()
    try:
        proc.wait(timeout=0.2)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()
    finally:
        proc.stdout.close()


class _Session:
    def __init__(self, proc, deadline, cancelled, *, inline=False):
        self.proc = proc
        self.inline = inline
        self.deadline = deadline
        self.cancelled = cancelled
        self.seq = 0
        self.sent = False
        os.set_blocking(proc.stdin.fileno(), False)

    def _remaining(self):
        if self.cancelled and self.cancelled():
            raise MCPError("MCP_CANCELLED", sent=self.sent)
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise MCPError("MCP_TIMEOUT", sent=self.sent)
        return remaining

    def _write(self, method, params, rid=None):
        body = {"jsonrpc": "2.0", "method": method, "params": params}
        if rid is not None:
            body["id"] = rid
        try:
            line = rfc8785.dumps(body) + b"\n"
            # A snapshot has a dedicated reader and one writer. Limit each write
            # to PIPE_BUF even on macOS. Never resend any byte after a short write.
            if self.inline and method == "tools/call" and params.get("name") == "read_snapshot":
                if len(line) > reader.MAX_FRAME:
                    raise MCPError("MCP_FRAME", sent=self.sent)
                pending = memoryview(line)
                while pending:
                    if not select.select([], [self.proc.stdin], [], min(self._remaining(), 0.025))[1]:
                        continue
                    count = os.write(self.proc.stdin.fileno(), pending[:512])
                    if not count:
                        raise MCPError("MCP_IO", sent=self.sent)
                    self.sent = True
                    pending = pending[count:]
                return
            # Retain the single atomic frame limit for the original pilot.
            if len(line) > 512:
                raise MCPError("MCP_FRAME", sent=self.sent)
            count = os.write(self.proc.stdin.fileno(), line)
            if method == "tools/call" and count:
                self.sent = True
            if count != len(line):
                raise MCPError("MCP_IO", sent=self.sent)
        except (ValueError, OSError):
            raise MCPError("MCP_IO", sent=self.sent) from None

    def notify(self, method):
        self._remaining()
        self._write(method, {})

    def _receive(self):
        data = bytearray()
        while True:
            remaining = self._remaining()
            try:
                if not select.select([self.proc.stdout], [], [], min(remaining, 0.025))[0]:
                    continue
                chunk = os.read(self.proc.stdout.fileno(), 8192)
            except (OSError, ValueError):
                raise MCPError("MCP_IO", sent=self.sent) from None
            if not chunk:
                raise MCPError("MCP_IO", sent=self.sent)
            data.extend(chunk)
            # The inline reply includes both structured cells and their escaped
            # text representation. Keep the original discovery and pilot bound.
            limit = reader.MAX_FRAME * (3 if self.inline and self.sent else 1)
            if len(data) > limit:
                raise MCPError("MCP_FRAME", sent=self.sent)
            if b"\n" in chunk:
                break
        if data.find(b"\n") != len(data) - 1:
            raise MCPError("MCP_FRAME", sent=self.sent)
        try:
            response = reader.decode(bytes(data))
        except (ValueError, RecursionError):
            raise MCPError("MCP_FRAME", sent=self.sent) from None
        if (
            not isinstance(response, dict)
            or response.get("jsonrpc") != "2.0"
            or type(response.get("id")) is not int
            or response["id"] != self.seq
            or set(response) != {"id", "result", "jsonrpc"}
            or not isinstance(response.get("result"), dict)
        ):
            raise MCPError("MCP_RESPONSE", sent=self.sent)
        return response["result"]

    def request(self, method, params):
        self._remaining()
        # An unsolicited frame or EOF may have arrived while the broker checked the grant.
        # The pinned server has no notifications or callbacks to process during this step.
        try:
            if select.select([self.proc.stdout], [], [], 0)[0]:
                raise MCPError("MCP_UNSOLICITED", sent=self.sent)
        except (ValueError, OSError):
            raise MCPError("MCP_IO", sent=self.sent) from None
        self.seq += 1
        self._write(method, params, self.seq)
        try:
            return self._receive()
        except MCPError as exc:
            if method != "initialize" and exc.code in {"MCP_TIMEOUT", "MCP_CANCELLED"}:
                try:
                    self._write("notifications/cancelled", {"requestId": self.seq})
                except MCPError:
                    pass
            raise


def _discover(session, tool_name=TOOL, pin=TOOL_DIGEST):
    result = session.request(
        "initialize",
        {
            "protocolVersion": PROTOCOL,
            "capabilities": {},
            "clientInfo": {"name": "closure", "version": "1.5.0"},
        },
    )
    caps = result.get("capabilities")
    if (
        result.get("protocolVersion") != PROTOCOL
        or result.get("serverInfo") != {"name": SERVER, "version": VERSION}
        or not isinstance(caps, dict)
        or not isinstance(caps.get("tools"), dict)
    ):
        raise MCPError("MCP_HANDSHAKE")
    session.notify("notifications/initialized")

    # All pages are checked before authorization. A second advertisement is ambiguous.
    names = set()
    cursors = set()
    query = {}
    for _ in range(4):
        listing = session.request("tools/list", query)
        if not isinstance(listing.get("tools"), list):
            raise MCPError("MCP_LIST")
        for tool in listing["tools"]:
            name = tool.get("name") if isinstance(tool, dict) else None
            if not isinstance(name, str) or not name or name in names or len(names) >= 32:
                raise MCPError("MCP_LIST")
            names.add(name)
            if name == tool_name:
                # Never compile or fetch an advertised schema or execute its description.
                try:
                    pinned = digest(tool) == pin
                except (ValueError, RecursionError):
                    pinned = False
                if not pinned:
                    raise MCPError("MCP_TOOL_CHANGED")
        if "nextCursor" not in listing:
            if tool_name not in names:
                raise MCPError("MCP_TOOL_MISSING")
            return
        cursor = listing["nextCursor"]
        if not isinstance(cursor, str) or not 1 <= len(cursor) <= 128 or cursor in cursors:
            raise MCPError("MCP_LIST")
        cursors.add(cursor)
        query = {"cursor": cursor}
    raise MCPError("MCP_LIST")


def _output(result, plan):
    edition = plan["arguments"]["edition"]
    # This client knows the two public reference examples; bind output to the requested edition.
    total = 20 if edition == "v1" else 24
    expected = {
        "edition": edition,
        "sha256": reader.FILES[edition][1],
        "n": 4,
        "sum": total,
        "mean": total / 4,
    }
    try:
        [block] = result["content"]
        if (
            result.get("isError", False) is not False
            or set(result) - {"isError", "structuredContent", "content"}
            or not isinstance(block, dict)
            or set(block) != {"type", "text"}
            or block["type"] != "text"
            or not isinstance(block["text"], str)
            or result["structuredContent"] != expected
            or reader.decode(block["text"].encode("utf-8")) != expected
        ):
            raise ValueError()
    except (ValueError, KeyError, TypeError, RecursionError):
        raise MCPError("MCP_OUTPUT", sent=True) from None
    return result["structuredContent"] | {
        name: plan[name] for name in ("protocol", "tool_digest", "plan_digest")
    }


def read(
    plan: dict,
    *,
    authorize: Callable[[str, dict], None],
    timeout: float = 5.0,
    cancelled: Callable[[], bool] | None = None,
) -> dict:
    """One synchronous, non-retrying call. Both authorization checks are mandatory."""
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
        raise MCPError("MCP_TIMEOUT")
    deadline = time.monotonic() + timeout
    if not isinstance(plan, dict) or not isinstance(plan.get("arguments"), dict):
        raise MCPError("MCP_ARGUMENTS")
    frozen = prepare(plan["arguments"].get("edition"))

    def gate(stage):
        if cancelled and cancelled():
            raise MCPError("MCP_CANCELLED")
        if plan != frozen:
            raise MCPError("MCP_PLAN_CHANGED")
        check = deepcopy(frozen)
        if authorize(stage, check) is not None:
            raise MCPError("MCP_DENIED")
        if check != frozen or plan != frozen:
            raise MCPError("MCP_PLAN_CHANGED")
        if cancelled and cancelled():
            raise MCPError("MCP_CANCELLED")
        if time.monotonic() >= deadline:
            raise MCPError("MCP_TIMEOUT")

    gate("probe")
    proc = _open()
    try:
        session = _Session(proc, deadline, cancelled)
        _discover(session)
        gate("call")
        result = session.request("tools/call", {"name": TOOL, "arguments": frozen["arguments"]})
        return _output(result, frozen)
    finally:
        _close(proc)


def read_snapshot(text: str, *, authorize: Callable[[str, str], None]):
    """One MCP process per authorized snapshot, without access to the store, ambient keys or paths."""
    from hashlib import sha256

    if type(text) is not str or not 0 < len(text.encode()) <= reader.SNAPSHOT_BYTES:
        raise MCPError("MCP_ARGUMENTS")
    sha = sha256(text.encode()).hexdigest()

    def gate(stage):
        if authorize(stage, sha) is not None:
            raise MCPError("MCP_DENIED", sent=stage == "result")

    gate("probe")
    proc = _open(inline=True)
    try:
        session = _Session(proc, time.monotonic() + 5.0, None, inline=True)
        _discover(session, "read_snapshot", SNAPSHOT_PIN)
        gate("call")
        parameters = {"name": "read_snapshot", "arguments": {"text": text, "sha256": sha}}
        result = session.request("tools/call", parameters)
        gate("result")
        expected = reader.snapshot(parameters["arguments"])
        try:
            [block] = result["content"]
            if (
                result.get("isError") is not False
                or block.get("type") != "text"
                or set(result) != {"isError", "content", "structuredContent"}
                or result["structuredContent"] != expected
                or reader.decode(block["text"].encode()) != expected
            ):
                raise ValueError
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            raise MCPError("MCP_OUTPUT", sent=True) from None
        return result["structuredContent"]["records"], dict(
            protocol=PROTOCOL,
            tool="read_snapshot",
            tool_digest=SNAPSHOT_PIN,
            source=sha,
            args=digest(parameters),
            reply=digest(expected),
        )
    finally:
        _close(proc)


def request_copy(tx, run, *, fence, slot, request, expected_digest):
    """Process-local MCP simulator. Its only effect is proposing to the approval gateway."""
    from . import effects

    require(
        isinstance(request, dict)
        and set(request) == {"jsonrpc", "method", "id", "params"}
        and type(request["id"]) in (int, str)
        and request["jsonrpc"] == "2.0"
        and request["method"] == "tools/call"
    )
    params = deepcopy(request["params"])
    require(
        isinstance(params, dict)
        and set(params) == {"name", "arguments"}
        and params["name"] == "simulator.copy"
    )
    action = params["arguments"]
    payload = {"run_id": run["id"], "fence": fence, "slot": slot, "action": action}
    require(validator("SimulatedAction").is_valid(action) and validator("Effect").is_valid(payload))
    require(digest(params) == expected_digest, "APPROVAL_STALE")
    require(
        tx.get("capabilities", action["tool_id"])["meta"]["config_ref"] == "simulator.copy",
        "SCOPE_DENIED",
    )
    approval = effects.propose(tx, run, payload)
    result = {"approval_id": approval["id"], "state": "pending"}
    return {
        "jsonrpc": "2.0",
        "id": request["id"],
        "result": {
            "structuredContent": result,
            "content": [{"type": "text", "text": rfc8785.dumps(result).decode()}],
        },
    }
