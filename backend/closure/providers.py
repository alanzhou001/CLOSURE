"""Closed, single-attempt model transports for the public M2 fixtures only."""

import asyncio
import difflib
import fcntl
import json
import os
import re
from datetime import datetime, UTC
import time
from pathlib import Path

import httpx

from .core import digest, require, stamp, parse
from .gateway import MODELS, REQUEST_CAP, Reply

ENDPOINTS = {
    "deepseek": "https://api.deepseek.com/chat/completions",
    "openai": "https://api.openai.com/v1/chat/completions",
}
SAMPLES = {"v1": [2, 4, 6, 8], "v2": [2, 4, 6, 12]}
SOURCE = "def mean(xs): return sum(xs) // len(xs)\n"
PATCH_PROMPT = (
    "Return only a unified diff correcting the integer division bug in mean.py. "
    "No fences, commentary, tools or other edits. Use exactly the following header, "
    "then a minus line for the original source and a plus line for the corrected source. "
    "Keep the function on one line.\n--- a/mean.py\n+++ b/mean.py\n@@ -1 +1 @@\n"
    "Original source:\n" + SOURCE.rstrip("\n")
)


def read_key(path, name):
    """Opt-in mode 0600 files. No eval, shell sourcing, environment or key copying."""
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as f:
        import stat

        info = os.fstat(f.fileno())
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid()
            and not info.st_mode & 0o077
            and info.st_size <= 4096,
            "INVALID_CREDENTIAL",
        )
        raw = f.read().strip()
    match = re.fullmatch(r"(?:export +)?" + name + r"""\s*=\s*(['"]?)([A-Za-z0-9_-]{20,350})\1""", raw)
    require(match is not None, "INVALID_CREDENTIAL")
    return match.group(2)


def body(provider, op, fields):
    require(provider in MODELS)
    if op == "host":
        require(fields == {"patch": "mean.py"})
        prompt = PATCH_PROMPT
        if provider == "openai":
            # This route transports the model's exact replacement line in a closed JSON field.
            prompt = (
                "Correct the integer division bug in mean.py. Preserve all other characters. "
                "Return JSON with only corrected_source, the full corrected single line, no newline. "
                "Original source:\n" + SOURCE.rstrip("\n")
            )
    elif op == "tool_probe":
        prompt = "Use the function record_count with the count of entries [1,2,3]. Do not use any other function."
    else:
        values = fields["values"]
        require(op in ("probe", "call"))
        if op == "call":
            require(values == SAMPLES.get(fields.get("edition")), "SCOPE_DENIED")
        else:
            require(values == [1, 2], "SCOPE_DENIED")
        prompt = (
            "Return only a JSON object with exactly n (integer count), sum (integer), mean (number, arithmetic average). Values: "
            + json.dumps(values)
        )
    data = dict(
        model=MODELS[provider], messages=[dict(role="user", content=prompt)], temperature=0, stream=False
    )
    if provider == "deepseek":
        data.update(max_tokens=256, thinking={"type": "disabled"})
    else:
        data.pop("temperature")
        data.update(max_completion_tokens=256, store=False, reasoning_effort="none")
    if op == "tool_probe":
        data["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": "record_count",
                    "description": "Describe the count. No actual function will be executed.",
                    "parameters": {
                        "type": "object",
                        "properties": {"n": {"type": "integer"}},
                        "additionalProperties": False,
                        "required": ["n"],
                    },
                },
            }
        ]
    elif op == "host" and provider == "openai":
        data["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": "replacement",
                "strict": True,
                "schema": {
                    "type": "object",
                    "properties": {"corrected_source": {"type": "string"}},
                    "required": ["corrected_source"],
                    "additionalProperties": False,
                },
            },
        }
    elif op != "host":
        data["response_format"] = {"type": "json_object"}
    require(len(json.dumps(data).encode()) <= 2048, "BUDGET_EXCEEDED")
    return data


def _slot(journal, rule, op, request):
    # A second, independent cap persists even across restored/recreated DBs.
    with os.fdopen(
        os.open(journal, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600), "a"
    ) as out:
        fcntl.flock(out, fcntl.LOCK_EX | fcntl.LOCK_NB)
        entries = [json.loads(line) for line in Path(journal).read_text().splitlines()]
        prior = [e for e in entries if e["provider"] == rule.provider]
        require(
            len(prior) < min(8, rule.max_calls)
            and (len(prior) + 1) * REQUEST_CAP <= rule.max_micro_usd
            and (len(entries) + 1) * REQUEST_CAP <= 100000,
            "BUDGET_EXCEEDED",
        )
        out.write(
            json.dumps(
                dict(
                    provider=rule.provider,
                    at=stamp(),
                    op=op,
                    request=digest(request),
                    ceiling_micro_usd=REQUEST_CAP,
                )
            )
            + "\n"
        )
        out.flush()
        os.fsync(out.fileno())


def decode(provider, op, data):
    usage = data.get("usage") or {}
    response = {"model": MODELS[provider], "available": False, "reason": "invalid_response"}
    if "error" in data:
        response["reason"] = "provider_rejected"
    elif data.get("model") == MODELS[provider] and data.get("choices"):
        item = data["choices"][0]
        msg = item.get("message", {})
        try:
            if op == "tool_probe":
                calls = msg.get("tool_calls", [])
                function = calls[0]["function"]
                valid = (
                    len(calls) == 1
                    and function["name"] == "record_count"
                    and json.loads(function["arguments"]) == {"n": 3}
                )
            elif op == "host":
                valid = item["finish_reason"] == "stop" and isinstance(msg.get("content"), str)
                if valid:
                    if provider == "openai":
                        answer = json.loads(msg["content"])
                        line = answer["corrected_source"]
                        valid = (
                            set(answer) == {"corrected_source"}
                            and isinstance(line, str)
                            and len(line) <= 150
                            and line.splitlines() == [line]
                            and line != SOURCE.rstrip("\n")
                        )
                        if valid:
                            response["diff"] = "".join(
                                difflib.unified_diff([SOURCE], [line + "\n"], "a/mean.py", "b/mean.py")
                            )
                    else:
                        response["diff"] = msg["content"]
            else:
                val = json.loads(msg["content"])
                valid = (
                    item["finish_reason"] == "stop"
                    and type(val) is dict
                    and set(val) == {"n", "sum", "mean"}
                    and type(val["n"]) is int
                    and type(val["sum"]) is int
                    and type(val["mean"]) in (int, float)
                    and abs(val["mean"]) < 1000
                )
                if op == "probe":
                    valid = valid and val == {"n": 2, "sum": 3, "mean": 1.5}
                if valid:
                    response["answer"] = val
            if valid:
                response.update(available=True, reason=None)
        except (KeyError, ValueError, TypeError, IndexError):
            pass
    return Reply(
        response, usage.get("prompt_tokens"), usage.get("completion_tokens"), receipt=data.get("id")
    )


class Transport:
    def __init__(self, credentials, journal, policy_file=None):
        self.policy_file = policy_file
        self.credentials = credentials
        self.journal = Path(journal)

    def __call__(self, rule, op, fields):
        async def limited():
            async with asyncio.timeout(rule.max_seconds):
                return await self.send(rule, op, fields)

        return asyncio.run(limited())

    async def send(self, rule, op, fields):
        from .gateway import load_policy

        name = rule.provider
        start = time.monotonic()
        catalog = name == "openai" and op == "probe" and fields == {"edition": "v1"}
        request = {"catalog": "fixed-public-ids"} if catalog else body(name, op, fields)
        key = read_key(self.credentials[name], rule.credential_env)
        async with httpx.AsyncClient(
            trust_env=False,
            follow_redirects=False,
            timeout=min(30, rule.max_seconds),
            transport=httpx.AsyncHTTPTransport(retries=0, trust_env=False),
        ) as client:
            if self.policy_file:
                require(load_policy(self.policy_file).get(name) == rule, "SCOPE_DENIED")
            _slot(self.journal, rule, op, request)
            require(
                parse(rule.expires) > datetime.now(UTC) and time.monotonic() - start < rule.max_seconds,
                "SCOPE_DENIED",
            )
            url = "https://api.openai.com/v1/models" if catalog else ENDPOINTS[name]
            async with client.stream(
                "GET" if catalog else "POST",
                url,
                json=None if catalog else request,
                headers={"Authorization": "Bearer " + key},
            ) as r:
                if r.status_code != 200:
                    reason = f"http_{r.status_code}"
                    async for part in r.aiter_bytes():
                        if len(part) <= 4096:
                            try:
                                code = json.loads(part)["error"]["code"]
                                if code in (
                                    "model_not_found",
                                    "unsupported_parameter",
                                    "invalid_api_key",
                                    "insufficient_quota",
                                    "unsupported_value",
                                    "rate_limit_exceeded",
                                ):
                                    reason += "_" + code
                            except (ValueError, KeyError, TypeError):
                                pass
                        break
                    return Reply({"model": MODELS[name], "available": False, "reason": reason})
                buf = bytearray()
                async for chunk in r.aiter_bytes():
                    require(time.monotonic() - start < rule.max_seconds, "DEPENDENCY_UNAVAILABLE")
                    require(len(buf) + len(chunk) <= 131072, "INVALID_INPUT")
                    buf.extend(chunk)
        if catalog:
            known = {
                "gpt-4.1-nano",
                "gpt-4.1-nano-2025-04-14",
                "gpt-5.4-nano",
                "gpt-5.4-nano-2026-03-17",
                "gpt-5-nano",
                "gpt-5-nano-2025-08-07",
                "gpt-4o-mini",
                "gpt-4o-mini-2024-07-18",
                "gpt-6-luna",
            }
            return Reply({"listed": sorted(known.intersection(v["id"] for v in json.loads(buf)["data"]))})
        return decode(name, op, json.loads(buf))
