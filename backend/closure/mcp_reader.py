"""The isolated, stdlib-only CLOSURE reference MCP server. No CLI/file/URL parameters."""

import csv
import hashlib
import io
import json
import os
import stat
import sys
from pathlib import Path

PROTOCOL = "2025-11-25"
SERVER = {"name": "closure-m1-reader", "version": "1.0.0"}
MAX_FRAME = 65536
ROOT = Path(__file__).resolve().parents[2]
# A package upgrade must deliberately pin the public inputs again.
FILES = {
    "v1": ("v1.csv", "cd6402401a8cd9a399bf1218c25d2a688e243c5b85d35671b87855ab3db0e226"),
    "v2": ("v2.csv", "f9182420503669d3b0287574ece861ac9772a87c8f2e7da76b1dbc9d4c9c0b50"),
}
EDITION = {"type": "string", "enum": ["v1", "v2"]}
TOOL = {
    "name": "verify_csv",
    "description": "Verify the bundled CLOSURE reproduction CSV and summarize column x.",
    "inputSchema": {
        "type": "object",
        "additionalProperties": False,
        "required": ["edition"],
        "properties": {"edition": EDITION},
    },
    "outputSchema": {
        "type": "object",
        "additionalProperties": False,
        "required": ["edition", "sha256", "n", "sum", "mean"],
        "properties": {
            "edition": EDITION,
            "sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
            "n": {"type": "integer", "minimum": 1},
            "sum": {"type": "integer"},
            "mean": {"type": "number"},
        },
    },
    "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
}


def _object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate key")
    return obj


def _constant(_):
    raise ValueError("Invalid number")


def decode(raw: bytes):
    return json.loads(raw.decode("utf-8"), object_pairs_hook=_object, parse_constant=_constant)


def _verified_csv(edition: str):
    filename, pinned = FILES[edition]
    directory = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(ROOT, directory)
    try:
        for child in ("examples", "m1-reproduction"):
            parent = fd
            fd = os.open(child, directory, dir_fd=parent)
            os.close(parent)
        file = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        try:
            info = os.fstat(file)
            if not stat.S_ISREG(info.st_mode) or info.st_size > 4096:
                raise ValueError()
            raw = os.read(file, 4097)
        finally:
            os.close(file)
    finally:
        os.close(fd)
    if hashlib.sha256(raw).hexdigest() != pinned:
        raise ValueError()
    rows = csv.reader(io.StringIO(raw.decode("ascii")))
    if next(rows) != ["x"]:
        raise ValueError()
    values = [int(cell) for [cell] in rows]
    total = sum(values)
    return {
        "edition": edition,
        "sha256": pinned,
        "n": len(values),
        "sum": total,
        "mean": total / len(values),
    }


def _reply(rid, result=None, error=None):
    msg = {"jsonrpc": "2.0", "id": rid}
    if error:
        msg["error"] = {"code": error, "message": "Request rejected"}
    else:
        msg["result"] = result
    sys.stdout.buffer.write(json.dumps(msg, ensure_ascii=True).encode("ascii") + b"\n")
    sys.stdout.buffer.flush()


def main():
    # No callbacks or parallel jobs. Cancellation for an already-completed call is a no-op.
    phase = "new"
    seen = set()
    for _ in range(256):
        line = sys.stdin.buffer.readline(MAX_FRAME + 1)
        if not line or len(line) > MAX_FRAME or not line.endswith(b"\n"):
            return
        try:
            msg = decode(line)
        except (ValueError, RecursionError):
            _reply(None, error=-32700)
            continue
        if (
            not isinstance(msg, dict)
            or msg.get("jsonrpc") != "2.0"
            or not isinstance(msg.get("method"), str)
        ):
            _reply(None, error=-32600)
            continue
        method = msg["method"]
        params = msg.get("params", {})
        if "id" not in msg:
            if phase == "starting" and method == "notifications/initialized" and isinstance(params, dict):
                phase = "ready"
            continue
        rid = msg["id"]
        if type(rid) not in (str, int) or rid in seen or set(msg) - {"jsonrpc", "id", "method", "params"}:
            _reply(None, error=-32600)
            continue
        seen.add(rid)
        if not isinstance(params, dict):
            _reply(rid, error=-32602)
        elif method == "ping":
            _reply(rid, {})
        elif phase == "new" and method == "initialize":
            if (
                params.get("protocolVersion") != PROTOCOL
                or not isinstance(params.get("capabilities"), dict)
                or not isinstance(params.get("clientInfo"), dict)
                or not all(isinstance(params["clientInfo"].get(k), str) for k in ("name", "version"))
            ):
                _reply(rid, error=-32602)
                continue
            _reply(
                rid, {"protocolVersion": PROTOCOL, "serverInfo": SERVER, "capabilities": {"tools": {}}}
            )
            phase = "starting"
        elif phase != "ready":
            _reply(rid, error=-32600)
        elif method == "tools/list":
            if set(params) - {"_meta"}:
                _reply(rid, error=-32602)
            else:
                _reply(rid, {"tools": [TOOL]})
        elif method == "tools/call":
            args = params.get("arguments")
            if (
                params.get("name") != TOOL["name"]
                or set(params) - {"name", "arguments", "_meta"}
                or not isinstance(args, dict)
                or set(args) != {"edition"}
                or not isinstance(args["edition"], str)
                or args["edition"] not in FILES
            ):
                _reply(rid, error=-32602)
                continue
            try:
                result = _verified_csv(args["edition"])
            except (ValueError, OSError, csv.Error):
                _reply(
                    rid,
                    {"isError": True, "content": [{"type": "text", "text": "Public input unavailable"}]},
                )
                continue
            _reply(
                rid,
                {
                    "isError": False,
                    "structuredContent": result,
                    "content": [{"type": "text", "text": json.dumps(result, sort_keys=True)}],
                },
            )
        else:
            _reply(rid, error=-32601)


if __name__ == "__main__":
    if len(sys.argv) != 1:
        raise SystemExit(2)
    main()
