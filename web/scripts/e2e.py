"""Run browser integration in a unique PostgreSQL schema and a private home."""

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from urllib.request import urlopen

from sqlalchemy import create_engine


def run(args):
    url = os.environ.get("CLOSURE_TEST_URL", "")
    if not url.startswith("postgresql+psycopg://"):
        raise ValueError("Set CLOSURE_TEST_URL to a test PostgreSQL database")
    web = Path(__file__).resolve().parents[1]
    if not (web / "dist/index.html").is_file():
        raise ValueError("Run npm run build before browser tests")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
    schema = "e2e_" + uuid.uuid4().hex
    engine = create_engine(url)
    (web / ".cache").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=web / ".cache") as home:
        env = dict(
            os.environ,
            CLOSURE_HOME=home,
            CLOSURE_SCHEMA=schema,
            CLOSURE_URL=url,
            CLOSURE_ORIGIN=origin,
            CLOSURE_PYTHON=sys.executable,
            CLOSURE_E2E="1",
            PYTHONDONTWRITEBYTECODE="1",
            PYTHONPATH=f"{web.parent / 'backend'}:{web.parent}",
        )
        env.pop("CLOSURE_PAIRING_TOKEN", None)
        env.pop("CLOSURE_M2_POLICY", None)
        env.pop("CLOSURE_ENGINEERING_CASE", None)
        env.pop("CLOSURE_M3", None)
        env.pop("CLOSURE_M4", None)
        env.pop("CLOSURE_M4_POLICY", None)
        env.pop("CLOSURE_M4_DEEPSEEK_FILE", None)
        mock_chat = any(Path(a).name in {"connections.spec.ts", "dialogue.spec.ts"} for a in args)
        managed = any(
            Path(a).name
            in {
                "models.spec.ts",
                "planning.spec.ts",
                "delegation.spec.ts",
                "conversation-projects.spec.ts",
                "conversation-local.spec.ts",
                "teamwork.spec.ts",
                "team-review.spec.ts",
                "team-retry.spec.ts",
                "team-study.spec.ts",
                "spawn.spec.ts",
                "reuse.spec.ts",
                "portfolio.spec.ts",
                "portfolio-flow.spec.ts",
            }
            for a in args
        )
        if (
            managed
            or mock_chat
            or any(Path(a).name in {"m4.spec.ts", "intakes.spec.ts", "apply.spec.ts"} for a in args)
        ):
            env.update(CLOSURE_M4="1", CLOSURE_M3="1")
        if any(Path(a).name == "m3.spec.ts" for a in args):
            env["CLOSURE_M3"] = "1"
        for key in (
            "OPENAI_API_KEY",
            "DEEPSEEK_API_KEY",
            "ANTHROPIC_API_KEY",
            "CLOSURE_OPENAI_FILE",
            "CLOSURE_DEEPSEEK_FILE",
        ):
            env.pop(key, None)
        if any(Path(a).name == "m2.spec.ts" for a in args):
            policy = Path(home) / "offline-policy.json"
            fd = os.open(policy, os.O_WRONLY | os.O_EXCL | os.O_CREAT, 0o600)
            with os.fdopen(fd, "w") as output:
                json.dump(
                    [
                        {
                            "provider": "mcp",
                            "account": "offline",
                            "purpose": "csv_read",
                            "fields": ["edition"],
                            "operations": ["probe", "call"],
                            "max_calls": 0,
                            "max_seconds": 10,
                            "max_micro_usd": 0,
                            "expires": "2020-01-01T00:00:00Z",
                        }
                    ],
                    output,
                )
            env["CLOSURE_M2_POLICY"] = str(policy)
        with engine.begin() as db:
            db.exec_driver_sql(f"CREATE SCHEMA {schema}")
        try:
            command = ["tests/m4_fixture.py"] if mock_chat else ["-m", "closure", "serve"]
            if managed:
                auto = any(
                    Path(a).name
                    in {
                        "spawn.spec.ts",
                        "delegation.spec.ts",
                        "conversation-projects.spec.ts",
                        "teamwork.spec.ts",
                        "team-review.spec.ts",
                        "team-retry.spec.ts",
                        "team-study.spec.ts",
                        "portfolio.spec.ts",
                        "portfolio-flow.spec.ts",
                    }
                    for a in args
                )
                command = ["tests/m4_fixture.py", "models-auto" if auto else "models"]
                if any(Path(a).name == "portfolio-flow.spec.ts" for a in args):
                    command = ["tests/m4_fixture.py", "portfolio"]
            server = subprocess.Popen([sys.executable, *command], env=env, cwd=web)
            try:
                for _ in range(240):
                    if server.poll() is not None:
                        raise RuntimeError("Local test controller stopped before startup")
                    if (Path(home) / "control.sock").exists():
                        try:
                            with urlopen(origin, timeout=1) as response:
                                if response.status == 200:
                                    break
                        except OSError:
                            pass
                    time.sleep(0.1)
                else:
                    raise RuntimeError("Local test controller did not start")
                return subprocess.call(["npm", "run", "e2e", "--", *args], env=env, cwd=web)
            finally:
                server.terminate()
                try:
                    server.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait()
        finally:
            with engine.begin() as db:
                db.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")
            engine.dispose()


if __name__ == "__main__":
    # Each spec owns its own server, database schema and file store.
    args = sys.argv[1:]
    named = [a for a in args if ".spec.ts" in a]
    rest = [a for a in args if a not in named]
    grep = next((a.partition("=")[2] for a in rest if a.startswith("--grep=")), None)
    if "--grep" in rest:
        grep = rest[rest.index("--grep") + 1]
    targets = []
    for spec in named or sorted(
        p.name for p in (Path(__file__).resolve().parents[1] / "tests").glob("*.spec.ts")
    ):
        phase = {
            "m2.spec.ts": "T16",
            "m3.spec.ts": "T20",
            "m4.spec.ts": "T25",
            "connections.spec.ts": "T26",
            "models.spec.ts": "T26",
            "dialogue.spec.ts": "T27",
            "intakes.spec.ts": "T28",
            "planning.spec.ts": "T29",
            "apply.spec.ts": "T30",
            "delegation.spec.ts": "T30",
            "conversation-projects.spec.ts": "T30",
            "conversation-local.spec.ts": "T30",
            "teamwork.spec.ts": "T33",
            "team-review.spec.ts": "T33",
            "team-retry.spec.ts": "T33",
            "team-study.spec.ts": "T39",
            "spawn.spec.ts": "T43",
            "reuse.spec.ts": "T44",
            "portfolio.spec.ts": "T47",
            "portfolio-flow.spec.ts": "T48",
        }.get(Path(spec).name, "T14")
        if (
            grep
            in {"T14", "T16", "T20", "T25", "T26", "T27", "T28", "T29", "T30", "T33", "T39", "T47", "T48"}
            and phase != grep
        ):
            continue
        targets.append([spec, *rest, *([] if grep is not None else ["--grep", phase])])
    if not targets:
        raise RuntimeError("No workbench browser suites found")
    for target in targets:
        entries = ["coordinator", "agent", "space", "manual"] if target[0] == "teamwork.spec.ts" else [""]
        for entry in entries:
            os.environ["CLOSURE_TEAM_ENTRY"] = (
                "retry" if Path(target[0]).name == "team-retry.spec.ts" else entry
            )
            code = run(target)
            if code:
                raise SystemExit(code)
