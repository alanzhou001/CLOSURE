"""Disposable real PostgreSQL for tests requiring a full server restart.

Only an isolated, freshly initialized cluster is controlled here. External
database URLs, user data directories and running instances are never used.
"""

import os
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

import pytest


def _pg_bin():
    choices = []
    if folder := os.getenv("CLOSURE_PG_BINDIR"):
        choices.append(Path(folder))
    if ctl := shutil.which("pg_ctl"):
        choices.append(Path(ctl).parent)
    if cfg := shutil.which("pg_config"):
        choices.append(Path(subprocess.check_output([cfg, "--bindir"], text=True).strip()))
    choices.extend(sorted(Path("/usr/lib/postgresql").glob("*/bin"), reverse=True))
    choices.extend(sorted(Path("/opt/homebrew/opt").glob("postgresql*/bin"), reverse=True))
    for path in choices:
        if all(os.access(path / name, os.X_OK) for name in ("initdb", "pg_ctl", "postgres")):
            return path.resolve()
    pytest.skip(
        "Restart needs initdb, pg_ctl and postgres. Set CLOSURE_PG_BINDIR to the server bin directory."
    )


class _PrivatePG:
    def __init__(self, root, binaries):
        self._folder = root
        self._data = root / "data"
        self._bin = binaries
        # Socket names are unique by directory. The server never listens on TCP.
        self.url = f"postgresql+psycopg://closure@/postgres?host={root}&port=55631"

    def _run(self, cmd, *args):
        process = subprocess.run(
            [str(self._bin / cmd), "-D", str(self._data), *args],
            text=True,
            capture_output=True,
            timeout=60,
            check=False,
        )
        if process.returncode:
            log = self._folder / "server.log"
            extra = log.read_text(errors="replace")[-2048:] if log.exists() else ""
            raise RuntimeError(f"{cmd} failed: {process.stderr[-1024:]} {extra}")

    def start(self):
        self._run(
            "pg_ctl",
            "-w",
            "-t",
            "45",
            "-l",
            str(self._folder / "server.log"),
            "-o",
            f"-k {self._folder} -c listen_addresses='' -p 55631",
            "start",
        )

    def stop(self):
        if (self._data / "postmaster.pid").exists():
            self._run("pg_ctl", "-w", "-t", "45", "-m", "fast", "stop")

    def restart(self):
        self.stop()
        self.start()


@contextmanager
def private_pg():
    binaries = _pg_bin()
    # Keep UNIX socket paths below platform limits, including on macOS.
    with tempfile.TemporaryDirectory(prefix="closure-test-", dir="/tmp") as tmp:
        pg = _PrivatePG(Path(tmp), binaries)
        pg._run("initdb", "-U", "closure", "-A", "trust", "--encoding=UTF8", "--locale=C")
        try:
            pg.start()
            yield pg
        finally:
            pg.stop()
