"""Local-only credential handles, server-owned model catalog and workspace spending fence.

A browser can name one of the published handles, never a file, secret, URL or price.
The legacy, fixed-sample policy remains a separate, mutually exclusive mode.
"""

import fcntl
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import threading
from dataclasses import asdict, dataclass
from pathlib import Path

from .chat_gateway import MAX_BODY, Gateway, request
from .core import SYSTEM, DomainError, digest, fail, fingerprint, parse, require
from .providers import read_key


@dataclass(frozen=True)
class Model:
    provider: str
    model: str
    declared_version: str
    endpoint: str
    input_price: int
    output_price: int
    ceiling_micro_usd: int


DEEPSEEK = "https://api.deepseek.com/chat/completions"
OPENAI = "https://api.openai.com/v1/chat/completions"
GPT = "gpt-4.1-mini-2025-04-14"
NANO = "gpt-5.4-nano-2026-03-17"
CATALOG = {
    item.model: item
    for item in (
        Model("deepseek", "deepseek-flash", "DeepSeek-V4.1-Flash-1214", DEEPSEEK, 300000, 1200000, 5000),
        Model("deepseek", "deepseek-v4-pro", "DeepSeek-V4-Pro-0813", DEEPSEEK, 1320000, 3960000, 21000),
        Model("openai", GPT, GPT, OPENAI, 400000, 1600000, 7000),
        Model("openai", NANO, NANO, OPENAI, 200000, 1250000, 5000),
    )
}
OUTPUT = 1024
RATE_CARD = digest([asdict(v) for v in CATALOG.values()])
# Upgrade compatibility is restricted to the exact v1.4 price card and an
# unchanged model, credential handle and key version. It never admits a new model.
PREVIOUS_RATES = digest([asdict(v) for v in CATALOG.values() if v.model != NANO])


def _approved(vault, model):
    return not vault.guard or model in getattr(vault.guard, "allowed_models", ("deepseek-flash",))


def _policy_ok(data, model):
    revisions = [RATE_CARD] if model.model == NANO else [RATE_CARD, PREVIOUS_RATES]
    return any(data["policy"] == digest([asdict(model), data["credential_ref"], r]) for r in revisions)


PROVIDERS = {"deepseek": "DEEPSEEK_API_KEY", "openai": "OPENAI_API_KEY"}
HANDLE = re.compile(r"(deepseek|openai)\.(local|[a-f0-9-]{36})")
PROMPT = """on run argv
    set vendor to item 1 of argv
    return text returned of (display dialog ("CLOSURE · " & vendor & " API Key" & return & "只保存在这台 Mac 上。网页和项目库不会收到密钥。") default answer "" with hidden answer buttons {"取消", "保存"} default button "保存" cancel button "取消" with title "添加本机模型凭据" giving up after 90)
end run"""


def private_file(path, flags, mode=0o600):
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, mode)
    try:
        info = os.fstat(fd)
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid()
            and info.st_nlink == 1
            and not info.st_mode & 0o077,
            "SCOPE_DENIED",
        )
        return fd
    except BaseException:
        os.close(fd)
        raise


class Vault:
    """A per-instance registry. Tests may supply isolated credentials and transport."""

    def __init__(self, root: Path, *, transport=None, prompt=None, guard=None):
        self.root = Path(root)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        require(
            self.root.resolve() == self.root
            and self.root.stat().st_uid == os.getuid()
            and not self.root.stat().st_mode & 0o077,
            "SCOPE_DENIED",
        )
        self.journal = self.root / "usage.jsonl"
        self.transport = transport
        self.guard = guard
        self.prompt = prompt
        self._dialog = threading.Lock()

    def path(self, handle):
        require(HANDLE.fullmatch(handle), "INVALID_CREDENTIAL")
        if handle.endswith(".local"):
            with os.fdopen(private_file(self.root / "linked.json", os.O_RDONLY)) as manifest:
                paths = json.load(manifest)
            require(
                handle in paths and isinstance(paths[handle], str) and Path(paths[handle]).is_absolute(),
                "INVALID_CREDENTIAL",
            )
            return Path(paths[handle])
        return self.root / (handle + ".env")

    def read(self, handle, provider):
        require(handle.startswith(provider + "."), "INVALID_CREDENTIAL")
        try:
            return read_key(self.path(handle), PROVIDERS[provider])
        except (OSError, KeyError, ValueError, TypeError, DomainError):
            fail("INVALID_CREDENTIAL", "本机密钥缺失、格式不符或权限已变化。")

    def handles(self):
        handles = []
        names = {p.stem for p in self.root.glob("*.env")} | {x + ".local" for x in PROVIDERS}
        for name in sorted(names):
            if match := HANDLE.fullmatch(name):
                try:
                    self.read(name, match[1])
                except DomainError:
                    continue
                handles.append({"provider": match[1], "credential_ref": name})
        return handles

    @property
    def native(self):
        return self.guard is None and (self.prompt is not None or sys.platform == "darwin")

    def add(self, provider, key, recheck):
        """The key parameter is the idempotency UUID, not a provider secret."""
        require(self.native and provider in PROVIDERS, "FEATURE_DISABLED")
        require(re.fullmatch(r"[a-f0-9-]{36}", key), "INVALID_INPUT")
        require(self._dialog.acquire(blocking=False), "CAPACITY_BUSY")
        try:
            handle = provider + "." + key
            dest = self.path(handle)
            require(
                not any(p != dest for p in self.root.glob("*." + key + ".env")), "IDEMPOTENCY_CONFLICT"
            )
            if not dest.exists():
                if self.prompt:
                    value = self.prompt(provider)
                else:
                    outcome = subprocess.run(
                        ["/usr/bin/osascript", "-e", PROMPT, provider],
                        capture_output=True,
                        timeout=100,
                        env={"PATH": "/usr/bin:/bin"},
                    )
                    require(
                        outcome.returncode == 0, "INVALID_INPUT", "已取消本机输入或未允许系统对话框。"
                    )
                    value = outcome.stdout.decode("utf-8").strip()
                require(
                    isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{20,350}", value),
                    "INVALID_INPUT",
                    "密钥格式无效，未保存。",
                )
                recheck()
                with tempfile.NamedTemporaryFile(mode="w", dir=self.root) as staging:
                    staging.write(PROVIDERS[provider] + "=" + value + "\n")
                    staging.flush()
                    os.fsync(staging.fileno())
                    os.link(staging.name, dest)
            self.read(handle, provider)
            return {"credential_ref": handle, "provider": provider}
        except (OSError, subprocess.SubprocessError, UnicodeError):
            fail("DEPENDENCY_UNAVAILABLE", "无法完成本机安全输入。")
        finally:
            self._dialog.release()

    def book(self, entry=None, account=None, link=None):
        """Serialize charges outside PostgreSQL too. A database copy cannot restore spent credits."""
        if entry is None and not os.path.lexists(self.journal):
            return {}
        flags = os.O_RDONLY if entry is None else os.O_RDWR | os.O_APPEND | os.O_CREAT
        try:
            with os.fdopen(private_file(self.journal, flags), "r" if entry is None else "a+") as f:
                fcntl.flock(f, fcntl.LOCK_EX if entry else fcntl.LOCK_SH)
                f.seek(0)
                items = {}
                for line in f:
                    row = json.loads(line)
                    work = row["work"]
                    require(
                        work not in items
                        and re.fullmatch("[a-f0-9]{64}", work)
                        and row["ceiling_micro_usd"] in {5000, 7000, 21000}
                        and isinstance(row["connection"], str),
                        "SCOPE_DENIED",
                    )
                    items[work] = (row["connection"], row["ceiling_micro_usd"])
                if entry is not None:
                    require(entry["work"] not in items, "IDEMPOTENCY_CONFLICT")
                    cost = entry["ceiling_micro_usd"]
                    within(items, account, cost)
                    within(items, link, cost, entry["connection"])
                    f.write(json.dumps(entry) + "\n")
                    f.flush()
                    os.fsync(f.fileno())
                return items
        except (OSError, ValueError, KeyError, TypeError):
            fail("SCOPE_DENIED", "无法核对模型计数，请检查本机账本。")


def spent(tx):
    items = tx.settings.models.book()
    for r in tx.all("_m2_calls"):
        d = r["data"]
        if d.get("managed") and d.get("work_id"):
            work = digest(d["work_id"])
            actual = (digest(d["connection_id"]), d["ceiling_micro_usd"])
            require(items.get(work, actual) == actual, "EVIDENCE_MISMATCH")
            items[work] = actual
    return items


def usage(items, connection=None):
    amount = [v for k, v in items.values() if connection is None or k == connection]
    return len(amount), sum(amount)


def within(items, limits, cost, connection=None):
    n, amount = usage(items, connection)
    require(
        n + int(bool(cost)) <= limits["max_calls"] and amount + cost <= limits["max_micro_usd"],
        "BUDGET_EXCEEDED",
        "已达到工作台或连接额度，请在设置中核对。",
    )


def available(tx):
    require(
        tx.settings.m4
        and tx.settings.models
        and tx.settings.chat is None
        and not tx.settings.permits
        and not tx.system["data"]["live_effects"]
        and not tx.system["meta"].get("recovery_id"),
        "FEATURE_DISABLED",
    )
    return tx.settings.models


def catalog(tx):
    from .orchestration import allocations, held

    require(tx.actor["role"] == "O" and tx.session_id, "SCOPE_DENIED")
    if not tx.settings.models:
        return {"managed": False}
    vault = available(tx)
    items = spent(tx)
    calls, funds = usage(items)
    holds = allocations(tx)
    pending, amount = held(holds)
    links = []
    for conn in tx.all("connections"):
        if not conn["data"].get("managed"):
            continue
        n, amt = usage(items, digest(conn["id"]))
        jobs, dollars = held(holds, conn["id"])
        try:
            resolve(tx, conn)
            valid = True
        except DomainError:
            valid = False
        links.append(
            {
                "connection_id": conn["id"],
                "usable": valid,
                "calls": n,
                "committed_micro_usd": amt,
                "held_calls": jobs,
                "held_micro_usd": dollars,
            }
        )
    return {
        "managed": True,
        "native_input": vault.native,
        "models": [asdict(m) for m in CATALOG.values() if _approved(vault, m.model)],
        "keys": vault.handles(),
        "rates": RATE_CARD,
        "calls": calls,
        "committed_micro_usd": funds,
        "held_calls": pending,
        "held_micro_usd": amount,
        "connections": links,
        "testing": vault.guard is not None,
    }


def account(tx):
    available(tx)
    row = tx.find("model_accounts", SYSTEM)
    require(row and row["data"]["enabled"], "FEATURE_DISABLED", "请在设置中启用模型账户。")
    expires = parse(row["data"]["expires"])
    require(expires > tx.now, "SCOPE_DENIED", "本机额度授权已过期。")
    tx.guard(lambda: require(expires > tx.now, "SCOPE_DENIED"))
    return row


def configuration(tx, p):
    vault = available(tx)
    model = CATALOG.get(p["model"])
    require(model and p["rates"] == RATE_CARD, "STALE_VERSION", "模型目录已变化，请重新确认。")
    require(_approved(vault, model.model), "SCOPE_DENIED")
    require(
        (MAX_BODY + 4096) * model.input_price + OUTPUT * model.output_price
        <= model.ceiling_micro_usd * 1000000,
        "BUDGET_EXCEEDED",
    )
    key = vault.read(p["credential_ref"], model.provider)
    return model, fingerprint(key)


def command(tx, name, p, version):
    vault = available(tx)
    require(tx.actor["role"] == "O" and tx.session_id, "SCOPE_DENIED")
    if name == "account.configure":
        current = tx.find("model_accounts", SYSTEM)
        require(current is not None or version is None, "STALE_VERSION")
        if current:
            require(version is not None, "INVALID_INPUT")
            tx.check_version(current, version)
        if p["enabled"]:
            require(not tx.system["data"]["paused"], "PAUSED")
            require(parse(p["expires"]) > tx.now, "INVALID_INPUT", "请选择未来的授权截止时间。")
            within(spent(tx), p, 0)
            if vault.guard:
                vault.guard.limits(p)
        else:
            from .dialogue import cancel

            for r in tx.all("turns"):
                if r["data"]["state"] in ("queued", "running"):
                    cancel(tx, r)
        if current:
            tx.touch(current)["data"].update(p)
            return current
        return tx.add("model_accounts", dict(p), id=SYSTEM)
    owner = account(tx)
    tx.check_version(owner, p["account_version"])
    conn = tx.get("connections", p["connection_id"]) if p["connection_id"] else None
    require(conn is not None or version is None, "STALE_VERSION")
    if conn:
        require(version is not None, "INVALID_INPUT")
        tx.check_version(conn, version)
        require(conn["data"].get("managed") and conn["data"]["enabled"], "INVALID_TRANSITION")
        require(
            not any(
                t["data"]["connection_id"] == conn["id"] and t["data"]["state"] in ("queued", "running")
                for t in tx.all("turns")
            ),
            "CAPACITY_BUSY",
        )
        within(spent(tx), p, 0, digest(conn["id"]))
    require(
        all(r["data"]["alias"] != p["alias"] or r == conn for r in tx.all("connections")),
        "STALE_VERSION",
        "连接名称已被使用。",
    )
    require("sk-" not in p["alias"].lower() and p["alias"] == p["alias"].strip())
    model, secret = configuration(tx, p)
    require(
        p["max_calls"] <= owner["data"]["max_calls"]
        and model.ceiling_micro_usd <= p["max_micro_usd"] <= owner["data"]["max_micro_usd"],
        "BUDGET_EXCEEDED",
    )
    policy = digest([asdict(model), p["credential_ref"], RATE_CARD])
    unchanged = bool(
        conn
        and conn["data"]["credential_ref"] == p["credential_ref"]
        and _policy_ok(conn["data"], model)
        and conn["meta"]["key_version"] == secret
    )
    if conn and not unchanged:
        require(
            not any(
                conn["id"] in (r["data"]["primary_id"], r["data"]["backup_id"])
                for r in tx.all("identities")
            ),
            "SCOPE_DENIED",
            "改用其他模型或密钥前，请先解除身份路由。",
        )
    data = dict(
        **asdict(model),
        account="workbench",
        managed=True,
        policy=policy,
        usage_scope="owner-chat",
        enabled=True,
        verified=unchanged and conn["data"]["verified"],
        expires=owner["data"]["expires"],
        capabilities=["text", "stream"],
        **{k: p[k] for k in ("max_calls", "max_micro_usd", "alias", "credential_ref")},
    )
    if conn:
        tx.touch(conn)["data"].update(data)
        conn["meta"]["key_version"] = secret
        return conn
    return tx.add("connections", data, {"key_version": secret})


def resolve(tx, conn, *, report=False):
    owner = account(tx)
    data = conn["data"]
    require(
        data["enabled"] and data.get("managed") and parse(data["expires"]) > tx.now,
        "SCOPE_DENIED",
        "连接授权已过期或已撤销，请重新保存连接。",
    )
    model, secret = configuration(tx, dict(data, rates=RATE_CARD))
    require(
        all(data[k] == v for k, v in asdict(model).items())
        and _policy_ok(data, model)
        and conn["meta"]["key_version"] == secret,
        "SCOPE_DENIED",
        "凭据或价格已变化，请重新核对。",
    )
    return Managed(tx.settings.models, owner, conn, model, report=report)


def capacity(tx, conn, *, reservation=None):
    from .orchestration import uncommitted

    cost = conn["data"]["ceiling_micro_usd"]
    items = spent(tx)
    within(items, account(tx)["data"], cost)
    within(items, conn["data"], cost, digest(conn["id"]))
    for current in (None, conn):
        calls, room = uncommitted(tx, items, current, exclude=reservation)
        require(calls >= 1 and room >= cost, "BUDGET_EXCEEDED", "可用额度已为获批任务预留。")


def managed_request(messages, model, *, report=False):
    # Only the trusted run step selects this shape. No options are read from a
    # browser request, material, tool response, delegate or model suggestion.
    shape = None
    if report and model == NANO:
        from .crew_tools import report_format

        shape = report_format(messages)
    return request(messages, model=model, max_output=OUTPUT, response_format=shape)


class Managed(Gateway):
    def __init__(self, vault, owner, conn, model, *, report=False):
        self.report = report
        self.vault = vault
        self.max_output = OUTPUT
        self._transport = vault.transport
        self.account = dict(owner["data"])
        self.link = dict(conn["data"])
        self.policy = model
        self.revision = self.link["policy"]
        self._key_version = conn["meta"]["key_version"]
        self.connection = digest(conn["id"])

    def request(self, messages):
        return managed_request(messages, self.policy.model, report=self.report)

    def validate(self, payload):
        require(payload == self.request(payload["messages"]), "SCOPE_DENIED")
        key = self.vault.read(self.link["credential_ref"], self.policy.provider)
        require(fingerprint(key) == self._key_version, "SCOPE_DENIED")
        body = json.dumps(payload, ensure_ascii=False)
        require(key not in body and not re.search(r"(?i)sk-[a-z0-9_-]{16,}", body), "SCOPE_DENIED")
        if self.vault.guard:
            self.vault.guard.check(payload)
        return key

    def _account(self, entry=None):
        require(entry and entry["provider"] == self.policy.provider, "SCOPE_DENIED")
        entry.update(connection=self.connection, ceiling_micro_usd=self.policy.ceiling_micro_usd)
        if self.vault.guard:
            self.vault.guard.admit(entry)
        self.vault.book(entry, self.account, self.link)
