"""Start and stop a repository-private PostgreSQL for a local workbench."""

import os
import shlex
import signal
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlencode

from closure.service import home, origin, serve


def bindir():
    picks = [home() / "pg-runtime/bin"]
    if explicit := os.getenv("CLOSURE_PG_BINDIR"):
        picks.insert(0, Path(explicit))
    if exe := shutil.which("pg_ctl"):
        picks.append(Path(exe).parent)
    if pg := shutil.which("pg_config"):
        picks.append(Path(subprocess.check_output([pg, "--bindir"], text=True).strip()))
    for p in picks:
        if all((p / k).is_file() for k in ("postgres", "pg_ctl", "initdb")):
            return p.resolve()
    raise SystemExit("Set CLOSURE_PG_BINDIR to the PostgreSQL 16 server bin directory.")


def pairing_command(root):
    """Direct the owner to the wrapper bound to this exact local instance."""
    base = Path(__file__).resolve().parents[1] / ".local"
    for name in ("m3", "m4"):
        if root == base / name:
            return f"scripts/{name} issue"
    if root == base:
        return "scripts/closure issue"
    return "scripts/closure issue with the same CLOSURE_HOME and CLOSURE_ORIGIN"


def main():
    if "CLOSURE_URL" in os.environ:
        raise SystemExit("Use make dev with an existing CLOSURE_URL.")
    pg = bindir()
    root = home()
    db = root / "development-pg"
    if db.is_symlink() or root.stat().st_uid != os.getuid():
        raise ValueError("Expected a private database directory owned by the current user")
    if len(str(root).encode()) > 84:
        raise ValueError("Select a shorter CLOSURE_HOME for the socket")
    if not db.exists():
        subprocess.run(
            [
                pg / "initdb",
                "-D",
                db,
                "-U",
                "closure",
                "-E",
                "UTF8",
                "--locale=C",
                "--auth-local=trust",
                "--auth-host=reject",
            ],
            check=True,
        )
    ctl = [pg / "pg_ctl", "-D", db, "-w"]
    options = f"-k {shlex.quote(str(root))} -p 55630 -c listen_addresses=''"
    subprocess.run([*ctl, "-l", root / "postgres.log", "-o", options, "start"], check=True)

    def terminate(*unused):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, terminate)
    try:
        os.environ["CLOSURE_URL"] = "postgresql+psycopg://closure@/postgres?" + urlencode(
            {"host": str(root), "port": 55630}
        )
        print("Open", origin(), f"and run {pairing_command(root)} in another terminal.", flush=True)
        serve(auto=True)
    finally:
        subprocess.run([*ctl, "-m", "fast", "stop"], check=True)


if __name__ == "__main__":
    main()
