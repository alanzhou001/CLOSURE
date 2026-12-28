"""Explicit, single-attempt dialogue transport. No client-provided URL, path, header or tool."""

import asyncio
import fcntl
import json
import os
import re
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .core import digest, fail, fingerprint, parse, require, stamp
from .gateway import MAX_TOTAL, REQUEST_CAP, Reply
from .providers import ENDPOINTS, MODELS, read_key

# Pin peak, uncached prices in micro-USD per million tokens. Payload size
# includes framing. Leave more than 50% input headroom for provider framing.
MAX_BODY = 8192
OUTPUT = 256
FIELD_POLICY = ["messages", "model", "max_tokens", "stream", "stream_options", "temperature", "thinking"]
PROBE = [{"role": "user", "content": "Reply with exactly OK."}]


# The narrowly scoped live acceptance policy never transmits identity, role,
# account, record IDs, private filenames or an arbitrary assistant response.
PUBLIC_THIRD = (
    "Turn 3. Report the current values of A and B, the file name and marker. "
    "Cite the correction by turn number and quote the exact replacement instruction. "
    "Use the form A=number, B=number, file=filename, marker=value, source=Turn N: quote."
)
PUBLIC_SEQUENCE = (
    r"Turn 1\. Remember A=[1-9][0-9]{4} and B=[1-9][0-9]{4} and the marker in the file\. Reply with exactly OK\."
    + re.escape("\n\n[File: marker.txt]\nCHECKPOINT=MAPLE\n[End file]"),
    r"Turn 2\. Correction: replace A with [1-9][0-9]{4}\. Keep B unchanged\. Reply with exactly OK\.",
    re.escape(PUBLIC_THIRD),
)


def public_test(messages):
    if messages == PROBE:
        return True
    if len(messages) not in (1, 3, 5):
        return False
    for pos, item in enumerate(messages):
        if set(item) != {"role", "content"}:
            return False
        if pos % 2 == 1:
            if item["role"] != "assistant" or item["content"].strip() != "OK":
                return False
        elif item["role"] != "user" or not re.fullmatch(PUBLIC_SEQUENCE[pos // 2], item["content"]):
            return False
    return True


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)
    provider: Literal["deepseek"]
    credential_ref: Literal["local.deepseek"]
    endpoint: Literal["https://api.deepseek.com/chat/completions"]
    model: Literal["deepseek-flash"]
    declared_version: Literal["DeepSeek-V4.1-Flash-1214"]
    account: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,30}$")
    scope: Literal["public-test", "owner-chat"]
    input_price: Literal[300000]
    output_price: Literal[1200000]
    max_calls: int = Field(ge=1, le=12)
    max_micro_usd: int = Field(ge=REQUEST_CAP, le=MAX_TOTAL)
    expires: str

    @model_validator(mode="after")
    def bounded(self):
        if parse(self.expires).tzinfo is None:
            raise ValueError("Expiry needs a timezone")
        if self.model != MODELS[self.provider] or self.endpoint != ENDPOINTS[self.provider]:
            raise ValueError("Unregistered provider")
        if (MAX_BODY + 4096) * self.input_price + OUTPUT * self.output_price > REQUEST_CAP * 1_000_000:
            raise ValueError("No enforceable price bound")
        return self


def load(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as f:
        s = os.fstat(f.fileno())
        require(
            stat.S_ISREG(s.st_mode)
            and s.st_uid == os.getuid()
            and not s.st_mode & 0o077
            and s.st_size <= 4096,
            "SCOPE_DENIED",
        )

        def unique(items):
            require(len(items) == len(dict(items)), "SCOPE_DENIED")
            return dict(items)

        return Policy.model_validate(json.loads(f.read(), object_pairs_hook=unique))


def request(messages, *, model=MODELS["deepseek"], max_output=OUTPUT, response_format=None):
    payload = {
        "model": model,
        "messages": messages,
        "stream": True,
        "stream_options": {"include_usage": True},
        "thinking": {"type": "disabled"},
        "temperature": 0,
        "max_tokens": max_output,
    }
    if model.startswith("gpt-"):
        payload.pop("thinking")
        if model.startswith("gpt-5."):
            payload.pop("temperature")
            payload["reasoning_effort"] = "none"
        payload["max_completion_tokens"] = payload.pop("max_tokens")
    if response_format is not None:
        payload["response_format"] = response_format
    require(
        len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()) <= MAX_BODY,
        "BUDGET_EXCEEDED",
        "本轮和历史超出输入上限，请缩短材料或新开会话。",
    )
    return payload


class Gateway:
    def __init__(self, policy_file, credential_file, *, transport=None):
        self.policy_file = Path(policy_file)
        self.credential_file = Path(credential_file)
        self.journal = self.policy_file.parent / "dialogue-paid.jsonl"
        self.policy = load(self.policy_file)
        self.revision = digest(self.policy.model_dump())
        self._key_version = fingerprint(read_key(self.credential_file, "DEEPSEEK_API_KEY"))
        self._transport = transport

    def credential(self):
        try:
            require(load(self.policy_file) == self.policy, "SCOPE_DENIED")
            key = read_key(self.credential_file, "DEEPSEEK_API_KEY")
            require(fingerprint(key) == self._key_version, "INVALID_CREDENTIAL")
            require(parse(self.policy.expires) > datetime.now(UTC), "SCOPE_DENIED")
            return key
        except (ValidationError, OSError, ValueError):
            fail("SCOPE_DENIED", "连接凭据或出域策略已失效。")

    def check(self, tx):
        self.credential()
        require(parse(self.policy.expires) > tx.now, "SCOPE_DENIED")
        tx.guard(lambda: require(parse(self.policy.expires) > tx.now, "SCOPE_DENIED"))

    def _account(self, entry=None):
        """An independent append-only counter survives replacement of a test database."""
        if entry is None and not os.path.lexists(self.journal):
            return 0, 0
        flags = os.O_NOFOLLOW | os.O_NONBLOCK
        flags |= os.O_RDONLY if entry is None else os.O_RDWR | os.O_CREAT | os.O_APPEND
        with os.fdopen(os.open(self.journal, flags, 0o600), "r" if entry is None else "a+") as f:
            info = os.fstat(f.fileno())
            require(
                stat.S_ISREG(info.st_mode)
                and info.st_uid == os.getuid()
                and not info.st_mode & 0o077
                and info.st_size <= 2**20,
                "SCOPE_DENIED",
            )
            fcntl.flock(f, fcntl.LOCK_EX)
            f.seek(0)
            items = [json.loads(line) for line in f]
            require(all(item["ceiling_micro_usd"] == REQUEST_CAP for item in items), "SCOPE_DENIED")
            total = len(items) * REQUEST_CAP
            if entry is not None:
                require(not any(item["work"] == entry["work"] for item in items), "IDEMPOTENCY_CONFLICT")
                require(
                    len(items) < self.policy.max_calls
                    and total + REQUEST_CAP <= self.policy.max_micro_usd,
                    "BUDGET_EXCEEDED",
                )
                f.write(json.dumps(entry) + "\n")
                f.flush()
                os.fsync(f.fileno())
            return len(items), total

    def counts(self):
        try:
            return self._account()
        except (OSError, KeyError, TypeError, ValueError):
            fail("SCOPE_DENIED", "独立计数文件不可用。")

    def validate(self, payload):
        key = self.credential()
        require(
            sorted(payload) == sorted(FIELD_POLICY) and payload == request(payload["messages"]),
            "SCOPE_DENIED",
        )
        body = json.dumps(payload, ensure_ascii=False)
        require(key not in body and not re.search(r"(?i)sk-[a-z0-9_-]{16,}", body), "SCOPE_DENIED")
        if self.policy.scope == "public-test":
            require(
                public_test(payload["messages"]), "SCOPE_DENIED", "当前授权仅允许固定的公开验收样例。"
            )
        return key

    async def stream(self, work, payload, on_text, admit):
        """Return a bounded response. Never parse or log HTTP error bodies."""
        async with asyncio.timeout(45):
            transport = self._transport or httpx.AsyncHTTPTransport(retries=0, trust_env=False)
            async with httpx.AsyncClient(
                transport=transport, trust_env=False, follow_redirects=False, timeout=30
            ) as client:
                await admit()
                key = self.validate(payload)
                self._account(
                    {
                        "at": stamp(),
                        "work": digest(work),
                        "request": digest(payload),
                        "policy": self.revision,
                        "provider": self.policy.provider,
                        "ceiling_micro_usd": REQUEST_CAP,
                    }
                )
                async with client.stream(
                    "POST", self.policy.endpoint, json=payload, headers={"Authorization": "Bearer " + key}
                ) as response:
                    if response.status_code != 200:
                        return Reply({"error": "http_" + str(response.status_code)})
                    return await decode(
                        response,
                        key,
                        on_text,
                        model=self.policy.model,
                        max_output=getattr(self, "max_output", OUTPUT),
                    )


async def decode(response, key, on_text, *, model=MODELS["deepseek"], max_output=OUTPUT):
    answer = ""
    receipt = None
    usage = {}
    finish = None
    seen_done = False
    buffered = b""
    total = 0
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        require(total <= 512 * 1024, "INVALID_INPUT")
        buffered += chunk
        while b"\n" in buffered:
            line, buffered = buffered.split(b"\n", 1)
            line = line.strip()
            if not line or line.startswith(b":"):
                continue
            require(line.startswith(b"data:") and not seen_done)
            body = line[5:].strip()
            if body == b"[DONE]":
                seen_done = True
                continue
            data = json.loads(body)
            require(data["model"] == model)
            ident = data["id"]
            require(isinstance(ident, str) and 0 < len(ident) <= 512 and receipt in (None, ident))
            receipt = ident
            if data.get("usage") is not None:
                usage = data["usage"]
            if not data["choices"]:
                continue
            [choice] = data["choices"]
            require(finish is None and not choice.get("delta", {}).get("tool_calls"))
            fragment = choice.get("delta", {}).get("content")
            if fragment:
                require(isinstance(fragment, str) and chr(0) not in fragment)
                answer += fragment
                require(key not in answer and len(answer.encode()) <= 16384, "INVALID_INPUT")
                # Hold a possible credential prefix across frame boundaries.
                if not any(answer.endswith(key[:i]) for i in range(1, min(len(answer), len(key)) + 1)):
                    await on_text(answer)
            if choice.get("finish_reason") is not None:
                finish = choice["finish_reason"]
                require(finish in ("stop", "length", "content_filter"))
    require(seen_done and finish and receipt and not buffered.strip())
    inp, out = usage.get("prompt_tokens"), usage.get("completion_tokens")
    for value, maximum in ((inp, MAX_BODY + 4096), (out, max_output)):
        require(value is None or type(value) is int and 0 <= value <= maximum)
    if finish != "stop":
        reason = "OUTPUT_LIMIT" if finish == "length" else "CONTENT_FILTER"
        return Reply({"error": reason, "model": model}, inp, out, receipt=receipt)
    require(answer.strip())
    return Reply({"text": answer, "model": model}, inp, out, receipt=receipt)
