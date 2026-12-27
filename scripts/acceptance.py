"""Run clean M0/M1 and offline M2/M3 gates with the browser, two databases and per-case evidence."""

import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import tempfile
import time
from datetime import datetime, UTC
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)


def git(*params):
    return subprocess.check_output(["git", *params], text=True).strip()


def digest(file):
    return hashlib.sha256(Path(file).read_bytes()).hexdigest()


def stamp():
    return datetime.now(UTC).isoformat()


def run():
    if git("status", "--porcelain"):
        raise RuntimeError("Commit the code to be measured before running acceptance")
    rev = git("rev-parse", "HEAD")
    tag = uuid4().hex[:10]
    root = ROOT / "evidence" / rev
    work = root / "T15" / tag
    work.mkdir(parents=True)
    print("Evidence", work.relative_to(ROOT), flush=True)
    env = dict(
        os.environ, CLOSURE_BROWSER="1", CLOSURE_EVIDENCE=str(work), CLOSURE_CHROME_CHANNEL="chrome"
    )
    for k in (
        "CLOSURE_URL",
        "CLOSURE_PAIRING_TOKEN",
        "PGPASSWORD",
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "OPENAI_API_KEY",
        "DEEPSEEK_API_KEY",
        "CLOSURE_M2_POLICY",
        "CLOSURE_M3",
        "CLOSURE_M4",
        "CLOSURE_M4_POLICY",
        "CLOSURE_M4_DEEPSEEK_FILE",
        "CLOSURE_OPENAI_FILE",
        "CLOSURE_DEEPSEEK_FILE",
        "ANTHROPIC_API_KEY",
    ):
        env.pop(k, None)
    sources = [
        "uv.lock",
        "web/package-lock.json",
        "migrations/versions/0001_core.py",
        "migrations/versions/0002_schedule.py",
        *Path("examples/m1-reproduction").glob("*.*"),
    ]
    data = dict(
        coverage="T01-T15 and offline T16-T22, T21 manual Mac window excluded",
        revision=rev,
        run=tag,
        started=stamp(),
        system=platform.system(),
        arch=platform.machine(),
        python=platform.python_version(),
        node=subprocess.check_output(["node", "-v"], text=True).strip(),
        inputs={str(f): digest(f) for f in sources},
        commands=[],
        status="blocked",
    )
    from sqlalchemy import create_engine

    engine = create_engine(env["CLOSURE_TEST_URL"])
    with engine.connect() as c:
        data["postgresql"] = c.exec_driver_sql("show server_version").scalar_one()
    engine.dispose()

    def save():
        for case in ["T%02d" % i for i in range(1, 23)] + [
            "review_input_race",
            "old_run_write",
            "ttl_unresolved",
        ]:
            dest = root / case / tag
            dest.mkdir(parents=True, exist_ok=True)
            (dest / "run.json").write_text(json.dumps(data, indent=2) + "\n")

    def invoke(cmd, cwd=ROOT):
        start = time.monotonic()
        record = {"command": ("cd web && " if cwd != ROOT else "") + " ".join(cmd), "start": stamp()}
        data["commands"].append(record)
        result = subprocess.run(cmd, env=env, cwd=cwd)
        record.update(
            end=stamp(), elapsed_seconds=round(time.monotonic() - start, 3), exit_code=result.returncode
        )
        if result.returncode:
            data["status"] = "failed"
            save()
            raise SystemExit(result.returncode)
        save()

    with tempfile.TemporaryDirectory() as cache:
        env.update(PYTHONPYCACHEPREFIX=cache, PATH=str(ROOT / ".venv/bin") + os.pathsep + env["PATH"])
        invoke(["make", "contract"])
        invoke(
            [
                "ruff",
                "check",
                "--select",
                "E7,E9,F",
                "backend",
                "tests",
                "scripts/m2_live.py",
                "scripts/m3_capture.py",
                "web/tests/m3_fixture.py",
            ]
        )
        invoke(
            [
                "python",
                "-m",
                "pytest",
                "-p",
                "tests.record",
                "-o",
                "enable_assertion_pass_hook=true",
                "-v",
                "-o",
                "faulthandler_timeout=90",
                "--durations=10",
                "--tb=short",
            ]
        )
        checks = json.loads((work / "pytest.json").read_text())
        if any(c["status"] != "passed" for c in checks.values()):
            raise RuntimeError("Missing or skipped checks")
        data.update(pytest=len(checks), assertions=sum(c["assertions"] for c in checks.values()))
        if data["assertions"] < 100:
            raise RuntimeError("Assertion capture disabled")
        invoke(["python", "scripts/e2e.py"], ROOT / "web")
    if git("rev-parse", "HEAD") != rev or git("status", "--porcelain"):
        raise RuntimeError("Source tree changed during run")
    for f in (
        "restart.json",
        "reproduction.json",
        "workbench.png",
        "t16-f09.json",
        "t16-f09.png",
        "m2-recovery.json",
        "m3-recovery.json",
        "t20-f10.json",
        "m3-schedule.png",
        *[f"m3-{width}.png" for width in (1440, 1280, 820, 390, 720)],
    ):
        if not (work / f).is_file():
            raise RuntimeError("Missing " + f)
    for stage in ("m2", "m3"):
        validate_recovery(work / f"{stage}-recovery.json")
    f10 = json.loads((work / "t20-f10.json").read_text())
    if f10["status"] != "passed" or f10["external"] or f10["errors"]:
        raise RuntimeError("Incomplete F10 offline")
    if json.loads((work / "t16-f09.json").read_text())["status"] != "passed":
        raise RuntimeError("Incomplete F09")
    data["browser"] = ["F09", "F10 offline"]
    check_browser(work, data, root, tag, rev, save)


def validate_recovery(path):
    recovery = json.loads(path.read_text())
    if set(recovery) != {"missing_at_t0", "approved_at_t0"} or not all(
        v["bad_file_denied"]
        and v["simulated_deliveries"] == 1
        and v["facts"] == 1
        and v["outstanding"] == 0
        and v["fabricated_attempts"] == 0
        for v in recovery.values()
    ):
        raise RuntimeError("Incomplete recovery drill")


def check_browser(work, data, root, tag, rev, save):
    for name in ("workspace", "transport", "identity", "revision", "approvals"):
        result = json.loads((work / f"t14-{name}.json").read_text())
        if result["suite"] != name or result["status"] != "passed":
            raise RuntimeError("Incomplete browser checks for " + name)
        if not all((work / image).stat().st_size > 0 for image in result["images"]):
            raise RuntimeError("Empty screenshot for " + name)
        data["browser"].append(name)
    for case in [f"T{i:02d}" for i in range(1, 23)] + [
        "review_input_race",
        "old_run_write",
        "ttl_unresolved",
    ]:
        if not (root / case / tag / "assertions.json").is_file():
            raise RuntimeError("No checks for " + case)
    data.update(ended=stamp(), status="passed")
    save()
    print(
        f"Evidence saved for {rev}, run {tag}, {data['pytest']} tests, {data['assertions']} assertion passes"
    )


if __name__ == "__main__":
    run()
