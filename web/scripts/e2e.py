"""Run browser integration in a unique PostgreSQL schema and a private home."""

import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import uuid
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
        env = dict(os.environ, CLOSURE_HOME=home, CLOSURE_SCHEMA=schema, CLOSURE_URL=url,
                   CLOSURE_ORIGIN=origin, CLOSURE_PYTHON=sys.executable, CLOSURE_E2E="1",
                   PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=f"{web.parent / 'backend'}:{web.parent}")
        env.pop("CLOSURE_PAIRING_TOKEN", None)
        with engine.begin() as db:
            db.exec_driver_sql(f"CREATE SCHEMA {schema}")
        try:
            server = subprocess.Popen([sys.executable, "-m", "closure", "serve"], env=env, cwd=web)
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
                    time.sleep(.1)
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
    targets = [args] if any(".spec.ts" in a for a in args) else [
        [spec.name, *args]
        for spec in sorted((Path(__file__).resolve().parents[1] / "tests").glob("*.spec.ts"))
    ]
    if not targets:
        raise RuntimeError("No workbench browser suites found")
    for target in targets:
        code = run(target)
        if code:
            raise SystemExit(code)
