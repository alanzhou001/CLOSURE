"""Local-only coding-host boundary for the trusted M2 gateway.

No subprocess starts without authorization. CLI output is an untrusted protocol,
not an artifact or permission to execute a command. See docs/M2-Hosts.md.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

_SANDBOX = Path("/usr/bin/sandbox-exec")
_MAX_SOURCE = 512 * 1024
_MAX_STREAM = 256 * 1024
_MAX_BINARY = 512 * 1024 * 1024
_FLAGS = {
    "codex": (
        "--json",
        "--model",
        "--local-provider",
        "--oss",
        "--sandbox",
        "--ignore-user-config",
        "--skip-git-repo-check",
        "resume",
    ),
    "claude": (
        "--print",
        "--model",
        "--bare",
        "--output-format",
        "--no-session-persistence",
        "--strict-mcp-config",
        "--tools",
        "--permission-mode",
        "--resume",
    ),
}


@dataclass(frozen=True)
class HostConfig:
    kind: str
    executable: Path
    sha256: str
    version: str
    model: str
    account: str
    revision: int
    endpoint_port: int | None = None
    provider: str = "gateway"
    endpoint_nonce: str = field(default="", repr=False)
    bridge_token: str = field(default="", repr=False)


@dataclass(frozen=True)
class HostJob:
    prompt: str = field(repr=False)
    files: Mapping[str, str] = field(repr=False)
    grant: str
    policy: str
    inputs: str
    timeout_seconds: int = 30
    review: bool = False


@dataclass(frozen=True)
class HostResult:
    status: str
    reason: str
    version: str = ""
    calls: int = 0
    seconds: int = 0
    elapsed_ms: int = 0
    diff: str = field(default="", repr=False)
    test_log: str = field(default="", repr=False)
    resumable: bool = False
    review: str = field(default="", repr=False)


class _Stop(Exception):
    def __init__(self, reason, status="unavailable"):
        self.status, self.reason = status, reason


def _invalid_number(_):
    raise ValueError("non-finite JSON")


def _strict_object(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError("duplicate field")
    return row


def _events(kind: str, data: bytes, model: str | None = None):
    """Keep only a private, canonical session ID. Require an explicit successful end."""

    def parse(text):
        row = json.loads(text, object_pairs_hook=_strict_object, parse_constant=_invalid_number)
        if not isinstance(row, dict):
            raise ValueError("invalid event")  # noqa: TRY004 - malformed serialized input
        return row

    text = data.decode("utf-8")
    if kind == "codex":
        rows = [parse(line) for line in text.splitlines() if line.strip()]
        # Some Codex releases warn once before the turn when a dated provider
        # ID lacks bundled metadata. This must not hide errors or tool events.
        if (
            model
            and len(rows) > 3
            and rows[1]
            == {
                "type": "item.completed",
                "item": {
                    "id": "item_0",
                    "type": "error",
                    "severity": "warning",
                    "message": f"Model metadata for `{model}` not found. Defaulting to fallback metadata; "
                    "this can degrade performance and cause issues.",
                },
            }
        ):
            rows.pop(1)
        events = [row.get("type") for row in rows]
        if (
            events[:2] != ["thread.started", "turn.started"]
            or events[-1:] != ["turn.completed"]
            or any(
                name not in ("item.started", "item.updated", "item.completed") for name in events[2:-1]
            )
        ):
            raise ValueError("invalid turn")
        sid = rows[0].get("thread_id")
    elif kind == "claude":
        row = parse(text)
        if (
            row.get("type") != "result"
            or row.get("subtype") != "success"
            or row.get("is_error") is not False
        ):
            raise ValueError("invalid result")
        sid = row.get("session_id")
        rows = [row]
    else:
        raise ValueError("unknown protocol")
    if not isinstance(sid, str) or str(UUID(sid)) != sid:
        raise ValueError("invalid session")
    return sid, rows


def _session_id(kind: str, data: bytes) -> str:
    return _events(kind, data)[0]


def _message(kind, raw, model=None):
    sid, rows = _events(kind, raw, model)
    if kind == "codex":
        messages = []
        for event in rows:
            if not event["type"].startswith("item."):
                continue
            item = event.get("item")
            if not isinstance(item, dict) or item.get("type") not in ("reasoning", "agent_message"):
                raise ValueError("unexpected host operation")
            if item["type"] == "agent_message" and event["type"] == "item.completed":
                messages.append(item.get("text"))
        if len(messages) != 1:
            raise ValueError("expected a single answer")
        message = messages[0]
    else:
        answer = rows[0]
        if answer.get("permission_denials") or answer.get("num_turns", 1) != 1:
            raise ValueError("unexpected tool request")
        message = answer.get("result")
    if not isinstance(message, str) or not message:
        raise ValueError("missing answer")
    return sid, message if message.endswith("\n") else message + "\n"


def apply_patch(files: Mapping[str, str], patch: str) -> dict[str, str]:
    """Apply one exact unified diff to authorized text in memory. No shell, git or filesystem."""
    if (
        not isinstance(patch, str)
        or not patch
        or len(patch.encode()) > _MAX_STREAM
        or any(ord(c) < 32 and c not in "\n\t" for c in patch)
        or not patch.endswith("\n")
    ):
        raise ValueError("invalid patch")
    lines = patch[:-1].split("\n")
    try:
        files = _validate_files(files)
    except _Stop:
        raise ValueError("invalid source files") from None
    result = dict(files)
    seen = set()
    pos = 0
    while pos < len(lines):
        name = lines[pos].removeprefix("--- a/")
        if (
            not lines[pos].startswith("--- a/")
            or name not in files
            or name in seen
            or pos + 1 >= len(lines)
            or lines[pos + 1] != "+++ b/" + name
        ):
            raise ValueError("unlisted or duplicate path")
        seen.add(name)
        pos += 2
        source = files[name].splitlines(keepends=True)
        out = []
        upto = 0
        while pos < len(lines) and lines[pos].startswith("@@"):
            header = re.fullmatch(
                r"@@ -(\d{1,7})(?:,(\d{1,7}))? \+(\d{1,7})(?:,(\d{1,7}))? @@(?: .*)?", lines[pos]
            )
            if not header:
                raise ValueError("invalid hunk")
            a, n, b, m = (int(v or 1) for v in header.groups())
            start = a - 1 if n else a
            if not upto <= start <= len(source):
                raise ValueError("position outside source")
            out.extend(source[upto:start])
            if len(out) != (b - 1 if m else b):
                raise ValueError("invalid destination")
            upto = start
            pos += 1
            while n > 0 or m > 0:
                if pos >= len(lines) or not lines[pos] or lines[pos][0] not in " +-":
                    raise ValueError("incomplete hunk")
                sign, content = lines[pos][0], lines[pos][1:] + "\n"
                if sign != "+":
                    if n <= 0 or upto >= len(source) or source[upto] != content:
                        raise ValueError("source mismatch")
                    upto += 1
                    n -= 1
                if sign != "-":
                    if m <= 0:
                        raise ValueError("length mismatch")
                    out.append(content)
                    m -= 1
                pos += 1
        out.extend(source[upto:])
        result[name] = "".join(out)
        if result[name] == files[name]:
            raise ValueError("no change")
    if sum(len(v.encode()) for v in result.values()) > _MAX_SOURCE:
        raise ValueError("result too large")
    return result


def _validate(cfg: HostConfig):
    def label(value):
        return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}", value)

    if (
        cfg.kind not in _FLAGS
        or not isinstance(cfg.executable, Path)
        or not cfg.executable.is_absolute()
        or not label(cfg.model)
        or not label(cfg.account)
        or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9.-]+)?", cfg.version)
        or not re.fullmatch(r"[0-9a-f]{64}", cfg.sha256)
        or type(cfg.revision) is not int
        or cfg.revision < 1
        or cfg.endpoint_port is not None
        and (type(cfg.endpoint_port) is not int or not 1024 <= cfg.endpoint_port <= 65535)
    ):
        raise _Stop("invalid_config")
    if cfg.provider == "gateway" and cfg.endpoint_port:
        if not all(
            re.fullmatch(r"[A-Za-z0-9_-]{16,128}", key)
            and not key.lower().startswith(("sk-", "ghp_", "github_pat_", "xoxb-", "xoxp-"))
            for key in (cfg.endpoint_nonce, cfg.bridge_token)
        ):
            raise _Stop("bridge_identity_required")
    elif (
        cfg.endpoint_nonce
        or cfg.bridge_token
        or cfg.provider not in ("gateway", "ollama")
        or cfg.provider == "ollama"
        and cfg.kind != "codex"
    ):
        raise _Stop("invalid_provider")
    if sys.platform != "darwin" or not _SANDBOX.is_file() or not os.access(_SANDBOX, os.X_OK):
        raise _Stop("isolation_unavailable")


def _material(job: HostJob):
    if (
        type(job.timeout_seconds) is not int
        or not 1 <= job.timeout_seconds <= 300
        or not all(
            isinstance(v, str) and 0 < len(v) <= 256 and v.isprintable()
            for v in (job.grant, job.policy, job.inputs)
        )
        or not isinstance(job.prompt, str)
        or not job.prompt.strip()
        or "\0" in job.prompt
        or len(job.prompt.encode()) > 32768
    ):
        raise _Stop("invalid_input")
    return _validate_files(job.files), job.prompt.encode()


def _validate_files(files):
    if not isinstance(files, Mapping) or not 1 <= len(files) <= 80:
        raise _Stop("invalid_input")
    files = dict(files)
    paths = set()
    total = 0
    for name, value in files.items():
        if (
            not isinstance(name, str)
            or len(name) > 220
            or name.lower() == "test.log"
            or not all(
                re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,99}", part) for part in name.split("/")
            )
            or not isinstance(value, str)
            or "\0" in value
            or "\r" in value
            or name.lower() in paths
        ):
            raise _Stop("invalid_file")
        total += len(value.encode())
        paths.add(name.lower())
    if (
        total > _MAX_SOURCE
        or any(any(str(p) in paths for p in Path(name).parents) for name in paths)
        or any(p.startswith("test.log/") for p in paths)
    ):
        raise _Stop("invalid_tree")
    return files


def _fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


_BUNDLED_CODEX = Path("CodexCLI.app/Contents/MacOS/codex")


def _location(cfg: HostConfig, root: Path):
    if cfg.kind == "codex" and cfg.executable.parts[-4:] == _BUNDLED_CODEX.parts:
        return root / _BUNDLED_CODEX
    return root / cfg.kind


def _copy_bundle(cfg: HostConfig, destination: Path):
    # The signed macOS application needs the original provisioning envelope.
    # Do not copy resources, helper programs, symlinks or arbitrary bundle contents.
    contents = cfg.executable.parent.parent
    directory = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as stack:
        bundle = os.open(contents, directory)
        stack.callback(os.close, bundle)
        signature = os.open("_CodeSignature", directory, dir_fd=bundle)
        stack.callback(os.close, signature)
        for name in (
            "Info.plist",
            "embedded.provisionprofile",
            "CodeResources",
            "_CodeSignature/CodeResources",
        ):
            source_dir = signature if "/" in name else bundle
            fd = os.open(Path(name).name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=source_dir)
            with os.fdopen(fd, "rb") as source:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode) or not 0 < st.st_size <= 2**20 or st.st_mode & 0o022:
                    raise _Stop("unsafe_bundle")
                data = source.read(st.st_size + 1)
                if len(data) != st.st_size:
                    raise _Stop("unsafe_bundle")
            target = destination.parent.parent / name
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with target.open("xb") as out:
                out.write(data)
            target.chmod(0o400)


def _copy_native(cfg: HostConfig, destination: Path):
    # Pin the exact bytes to a private, read-only file. Never run an npm shim,
    # a shell script, a PATH match, or a binary pulled from the supplied files.
    fd = os.open(cfg.executable, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or not 0 < st.st_size <= _MAX_BINARY or st.st_mode & 0o022:
            raise _Stop("unsafe_executable")
        head = source.read(4)
        if head not in (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):
            raise _Stop("native_executable_required")
        source.seek(0)
        digest = hashlib.sha256()
        destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with destination.open("xb") as out:
            left = st.st_size
            while left:
                data = source.read(min(left, 1024 * 1024))
                if not data:
                    raise _Stop("binary_changed")
                left -= len(data)
                digest.update(data)
                out.write(data)
        if digest.hexdigest() != cfg.sha256 or source.read(1):
            raise _Stop("binary_changed")
    destination.chmod(0o500)
    if destination.parts[-4:] == _BUNDLED_CODEX.parts:
        _copy_bundle(cfg, destination)


def _profile(exe: Path, tree: Path, private: Path, port: int | None, *, managed=False):
    # All three paths are generated locally; no untrusted path or hostname enters SBPL.
    root = tree.parent
    if (
        not re.fullmatch(r"/private/tmp/closure-host-[A-Za-z0-9_-]+", str(root))
        or tree != root / "tree"
        or private != root / "private"
        or exe not in (root / "codex", root / "claude", root / _BUNDLED_CODEX)
    ):
        raise _Stop("unsafe_root")
    network = "" if port is None else f'(allow network-outbound (remote tcp "localhost:{port}"))'
    preferences = ""
    if managed and exe.name == "codex":
        # Synchronizing mandatory Codex policies requires both change counters.
        # Exclude global preference reads, preference writes and user home files.
        preferences = f"""
(allow file-read-metadata (literal "/etc"))
(allow mach-lookup (global-name "com.apple.cfprefsd.daemon") (global-name "com.apple.cfprefsd.agent"))
(allow ipc-posix-shm-read-data
    (ipc-posix-name "apple.cfprefs.daemonv1") (ipc-posix-name "apple.cfprefs.{os.getuid()}v1"))
(allow user-preference-read (preference-domain "com.openai.codex"))
"""
    return f"""(version 1)
(deny default)
(import "dyld-support.sb")
(allow sysctl-read (sysctl-name "hw.pagesize_compat"))
(allow file-read* (subpath "/usr/share/icu"))
(allow file-read-metadata (literal "/private") (literal "/private/tmp") (literal "{root}"))
(allow process-exec (literal "{exe}"))
(allow file-read* file-map-executable
    (literal "{exe}") (subpath "/usr/lib") (subpath "/System/Library"))
(allow file-read* (subpath "{tree}"))
(allow file-read* file-write* (subpath "{private}"))
(allow file-read* (literal "/dev/urandom") (literal "/dev/random"))
(allow file-read* file-write-data (literal "/dev/null"))
{preferences}{network}"""


def _command(cfg: HostConfig, root: Path, operation: str, session: str | None):
    exe = _location(cfg, root)
    tree = root / "tree"
    private = root / "private"
    probe = operation in ("version", "help")
    port = None if probe else cfg.endpoint_port
    if port and cfg.provider == "gateway" and session:
        raise _Stop("session_mismatch")
    argv = [str(_SANDBOX), "-p", _profile(exe, tree, private, port, managed=not probe), str(exe)]
    env = {
        "HOME": str(private),
        "TMPDIR": str(private / "tmp"),
        "PATH": "/usr/bin:/bin",
        "LANG": "C",
        "NO_COLOR": "1",
    }
    base = f"http://127.0.0.1:{port}/{cfg.endpoint_nonce}"
    if cfg.kind == "codex":
        env.update(CODEX_HOME=str(private / "codex"), CFFIXED_USER_HOME=str(private))
        args = [
            "exec",
            "--json",
            "--ignore-user-config",
            "--skip-git-repo-check",
            "--sandbox",
            "read-only",
            "--model",
            cfg.model,
        ]
        settings = [
            "features.shell_tool=false",
            "features.shell_snapshot=false",
            "features.multi_agent=false",
            "features.view_image=false",
            "features.apps=false",
            'web_search="disabled"',
            'approval_policy="never"',
        ]
        if port and cfg.provider == "gateway":
            env["CLOSURE_BRIDGE_TOKEN"] = cfg.bridge_token
            settings += [
                'model_provider="closure_gateway"',
                'model_providers.closure_gateway.name="CLOSURE"',
                f'model_providers.closure_gateway.base_url="{base}/v1"',
                'model_providers.closure_gateway.env_key="CLOSURE_BRIDGE_TOKEN"',
                'model_providers.closure_gateway.wire_api="responses"',
                "model_providers.closure_gateway.requires_openai_auth=false",
                "model_providers.closure_gateway.request_max_retries=0",
                "model_providers.closure_gateway.stream_max_retries=0",
            ]
        else:
            args += ["--oss", "--local-provider", "ollama"]
            if port:
                env.update(
                    CODEX_OSS_PORT=str(port),
                    CODEX_OSS_BASE_URL=f"http://127.0.0.1:{port}/v1",
                    OLLAMA_HOST=f"http://127.0.0.1:{port}",
                )
        for value in settings:
            args += ["-c", value]
        if session:
            args += ["resume", session]
        args += ["-"]
    else:
        env.update(
            CLAUDE_CONFIG_DIR=str(private / "claude"),
            CLAUDE_CODE_TMPDIR=str(private / "tmp"),
            CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
            DISABLE_AUTOUPDATER="1",
        )
        if port:
            env.update(ANTHROPIC_BASE_URL=base, ANTHROPIC_AUTH_TOKEN=cfg.bridge_token)
        args = [
            "--print",
            "--bare",
            "--strict-mcp-config",
            "--output-format",
            "json",
            "--tools",
            "",
            "--permission-mode",
            "dontAsk",
            "--model",
            cfg.model,
        ]
        if port:
            args += ["--no-session-persistence"]
        elif session:
            args += ["--resume", session]
    if operation == "version":
        args = ["--version"]
    elif operation == "help":
        args = ["exec", "--help"] if cfg.kind == "codex" else ["--help"]
    return argv + args, env


def _stop_group(proc):
    if proc.poll() is not None:
        return True
    for sig, wait in [(signal.SIGTERM, 0.2), (signal.SIGKILL, 0.8)]:
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=wait)
            return True
        except subprocess.TimeoutExpired:
            continue
    return False


def _io(proc, prompt, check):
    # Concurrent bounded reads avoid both pipe deadlocks and unbounded transcript buffering.
    out, err = bytearray(), bytearray()
    with selectors.DefaultSelector() as selector:
        for stream in (proc.stdout, proc.stderr):
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ)
        if prompt:
            os.set_blocking(proc.stdin.fileno(), False)
            selector.register(proc.stdin, selectors.EVENT_WRITE)
        else:
            proc.stdin.close()
        while selector.get_map() or proc.poll() is None:
            check()
            for key, _ in selector.select(0.04):
                if key.fileobj is proc.stdin:
                    try:
                        prompt = prompt[os.write(key.fd, prompt[:4096]) :]
                    except BrokenPipeError:
                        prompt = b""
                    if not prompt:
                        selector.unregister(key.fd)
                        proc.stdin.close()
                    continue
                buf = os.read(key.fd, 8192)
                if not buf:
                    selector.unregister(key.fd)
                else:
                    (out if key.fileobj is proc.stdout else err).extend(buf)
                    if len(out) + len(err) > _MAX_STREAM:
                        raise _Stop("output_limit", "unknown")
            if not selector.get_map() and proc.poll() is None:
                time.sleep(0.01)
        check()
    if proc.returncode:
        if re.search(
            rb"authentication failed|not logged in|login required|invalid api key|unauthorized",
            err + out,
            re.IGNORECASE,
        ):
            raise _Stop("login_unavailable")
        if b"sandbox-exec:" in err or b"Operation not permitted" in err:
            raise _Stop("isolation_unavailable")
        if re.search(
            rb"unexpected argument|unknown option|unknown argument|unrecognized option",
            err,
            re.IGNORECASE,
        ):
            raise _Stop("flag_unavailable")
        raise _Stop(
            f"host_signal_{-proc.returncode}" if proc.returncode < 0 else f"host_exit_{proc.returncode}",
            "unknown",
        )
    return bytes(out)


class HostAdapter:
    """Single-tenant, single-flight runner. Use one instance per private host session."""

    def __init__(
        self,
        config: HostConfig,
        authorize: Callable[[str, dict], None] | None = None,
        *,
        active: Callable[[], bool] = lambda: True,
        verify: Callable[[dict[str, str]], str] | None = None,
    ):
        self._cfg = config
        self._authorize = authorize
        self._active = active
        self._verify = verify
        self._lock = threading.Lock()
        self._cancelled = threading.Event()
        self._closed = False
        self._tmp = None
        self._expires = 0.0
        self._session = None
        self._observed = ""
        self._binding = None
        self._running = False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self._closed = True
        self.cancel()
        with self._lock:
            self._clear()

    def cancel(self) -> bool:
        """Request cancellation. Only execute() reports whether exit was observed."""
        if not self._running:
            return False
        self._cancelled.set()
        return True

    def _clear(self):
        self._expires = 0
        self._session = self._binding = None
        if self._tmp:
            self._tmp.cleanup()
            self._tmp = None

    def _reset_session(self):
        self._session = self._binding = None
        if self._tmp:
            root = Path(self._tmp.name)
            for directory in ("private", "tree"):
                path = root / directory
                if path.exists():
                    shutil.rmtree(path)
                path.mkdir(mode=0o700)
            for name in ("tmp", "codex", "claude"):
                (root / "private" / name).mkdir(mode=0o700)

    def _alive(self):
        try:
            return self._active() is True and not self._closed and not self._cancelled.is_set()
        except Exception:  # noqa: BLE001 - A failing lease check always revokes the call.
            return False

    def _permit(self, op, details):
        cfg = self._cfg
        manifest = {
            "kind": cfg.kind,
            "model": cfg.model,
            "account": cfg.account,
            "revision": cfg.revision,
            "version": cfg.version,
            "sha256": cfg.sha256,
            "provider": cfg.provider,
            "endpoint_port": cfg.endpoint_port if op != "probe" else None,
            **details,
        }
        if not self._alive() or not self._authorize:
            raise _Stop("denied")
        try:
            if self._authorize(op, manifest.copy()) is not None:
                raise PermissionError
        except Exception:  # noqa: BLE001 - Authorization errors may contain policy data.
            raise _Stop("denied") from None

    def _process(self, operation, prompt, deadline):
        def check():
            if not self._alive():
                raise _Stop("stopped", "cancelled")
            if time.monotonic() >= deadline:
                raise _Stop("deadline", "timeout")

        root = Path(self._tmp.name)
        command, env = _command(self._cfg, root, operation, self._session)
        check()
        launched = time.monotonic()
        proc = subprocess.Popen(
            command,
            cwd=root / "tree",
            env=env,
            shell=False,
            close_fds=True,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            bufsize=0,
        )
        if operation in ("call", "resume"):
            self._calls = 1
        try:
            return _io(proc, prompt, check)
        finally:
            stopped = _stop_group(proc)
            # Use paid time inside the authorized window. Raw wall time includes
            # process reaping and cleanup and is always reported separately.
            self._runtime += max(0, min(time.monotonic(), deadline) - launched)
            for f in (proc.stdin, proc.stdout, proc.stderr):
                f.close()
            if not stopped:
                raise _Stop("exit_unconfirmed", "unknown")

    def probe(self) -> HostResult:
        return self._run("probe", None)

    def execute(self, job: HostJob, *, resume: bool = False) -> HostResult:
        return self._run("resume" if resume else "call", job)

    def _probe(self, deadline):
        self._clear()
        self._permit("probe", {"calls": 0, "seconds": 10})
        self._tmp = tempfile.TemporaryDirectory(prefix="closure-host-", dir="/private/tmp")
        root = Path(self._tmp.name)
        _copy_native(self._cfg, _location(self._cfg, root))
        self._reset_session()
        version = self._process("version", b"", deadline).decode().strip()
        cfg = self._cfg
        pattern = r"codex-cli (.+)" if cfg.kind == "codex" else r"(.+) \(Claude Code\)"
        found = re.fullmatch(pattern, version)
        if not found or not re.fullmatch(
            r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}(?:[-+][A-Za-z0-9.-]{1,32})?", found[1]
        ):
            raise _Stop("version_unrecognized")
        self._observed = found[1]
        if self._observed != cfg.version:
            raise _Stop("version_mismatch")
        help_text = self._process("help", b"", deadline).decode()
        for name in _FLAGS[cfg.kind]:
            if not re.search(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", help_text):
                raise _Stop("flag_unavailable_" + name.strip("-").replace("-", "_"))
        self._expires = time.monotonic() + 120
        self._reset_session()

    def _execute(self, operation, job, deadline):
        if time.monotonic() >= self._expires or self._tmp is None:
            raise _Stop("probe_required")
        files, prompt = _material(job)
        cfg = self._cfg
        fixed = {
            "grant": job.grant,
            "policy": job.policy,
            "inputs": job.inputs,
            "files_sha256": _fingerprint(files),
        }
        binding = _fingerprint(
            [
                fixed,
                cfg.kind,
                cfg.version,
                cfg.sha256,
                cfg.account,
                cfg.revision,
                cfg.model,
                cfg.provider,
                cfg.endpoint_port,
                cfg.endpoint_nonce,
            ]
        )
        if operation == "resume" and (not self._session or binding != self._binding):
            raise _Stop("session_mismatch")
        self._permit(
            operation,
            dict(
                **fixed,
                calls=1,
                seconds=job.timeout_seconds,
                prompt_sha256=hashlib.sha256(prompt).hexdigest(),
            ),
        )
        if operation == "call":
            self._reset_session()
            for name, data in files.items():
                path = Path(self._tmp.name) / "tree" / name
                path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                with path.open("xb") as target:
                    target.write(data.encode())
                path.chmod(0o400)
        if time.monotonic() >= self._expires:
            raise _Stop("probe_required")
        raw = self._process(operation, prompt, deadline)
        sid, patch = _message(cfg.kind, raw, cfg.model)
        if operation == "resume" and self._session != sid:
            raise _Stop("session_changed", "unknown")
        if cfg.bridge_token and (cfg.bridge_token in patch or cfg.endpoint_nonce in patch):
            raise _Stop("secret_in_output", "unknown")
        if job.review:
            if not cfg.bridge_token or cfg.provider != "gateway" or not cfg.endpoint_port or self._verify:
                raise _Stop("review_not_bound")
            review = json.loads(patch, object_pairs_hook=_strict_object, parse_constant=_invalid_number)
            if (
                not isinstance(review, dict)
                or set(review) != {"verdict", "reason", "patch"}
                or review["verdict"] not in ("approve", "reject")
                or type(review["reason"]) is not str
                or not 1 <= len(review["reason"].strip()) <= 1200
                or not re.fullmatch(r"[a-f0-9]{16}", review["patch"])
            ):
                raise _Stop("invalid_review", "failed")
        else:
            updated = apply_patch(files, patch)
        log = ""
        if self._verify:
            try:
                log = self._verify(updated)
                if (
                    not isinstance(log, str)
                    or not log.strip()
                    or len(log.encode()) > 65536
                    or "\0" in log
                ):
                    raise ValueError
                if cfg.bridge_token and (cfg.bridge_token in log or cfg.endpoint_nonce in log):
                    raise ValueError
            except Exception:  # noqa: BLE001 - Never relay verifier diagnostics or source text.
                raise _Stop("verification_failed", "failed") from None
        if not self._alive():
            raise _Stop("stopped", "cancelled")
        if time.monotonic() >= deadline:
            raise _Stop("deadline", "timeout")
        if cfg.provider == "gateway" and cfg.endpoint_port:
            # HostBridge is a one-shot capability. A successful turn cannot
            # authorize a second request, even when the CLI provided an ID.
            self._reset_session()
        else:
            self._session = sid
            self._binding = binding
        return patch, log

    def _run(self, operation, job):
        if not self._lock.acquire(blocking=False):
            return HostResult("unavailable", "busy")
        self._cancelled.clear()
        self._running = True
        self._calls = 0
        self._runtime = 0.0
        self._observed = ""
        start = time.monotonic()
        try:
            probe = operation == "probe"
            patch = log = ""
            try:
                _validate(self._cfg)
                if probe:
                    self._probe(start + 10)
                    status, reason = "available", "protocol_only"
                else:
                    patch, log = self._execute(operation, job, start + job.timeout_seconds)
                    status, reason = (
                        "succeeded",
                        "verified" if self._verify else "review_only" if job.review else "patch_only",
                    )
            except _Stop as stop:
                status, reason = stop.status, stop.reason
            except Exception:  # noqa: BLE001 - Hide host and filesystem details at the trust boundary.
                status, reason = (
                    ("unknown", "invalid_host_result") if self._calls else ("unavailable", "setup_failed")
                )
            if probe and status != "available":
                self._clear()
                status = "unavailable"
            elif not probe and status != "succeeded":
                try:
                    self._reset_session()
                except OSError:
                    self._clear()
                    status, reason = "unknown", "cleanup_failed"
            elapsed = time.monotonic() - start
            return HostResult(
                status,
                reason,
                self._cfg.version if self._expires else self._observed,
                self._calls,
                math.ceil(self._runtime),
                round(elapsed * 1000),
                "" if job and job.review else patch,
                log,
                bool(self._session),
                patch if job and job.review else "",
            )
        finally:
            self._running = False
            self._lock.release()
