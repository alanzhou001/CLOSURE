"""Run clean M0/M1 and offline M2/M3/M4 gates with the browser, two databases and per-case evidence."""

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
CASES = [f"T{i:02d}" for i in (*range(1, 23), *range(24, 28))]
WIDTHS = (1440, 1280, 820, 390, 720)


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
        "docs/results/m4-trial.json",
        "migrations/versions/0001_core.py",
        "migrations/versions/0002_schedule.py",
        "migrations/versions/0003_contract.py",
        "migrations/versions/0004_identities.py",
        "migrations/versions/0005_connections.py",
        "migrations/versions/0006_conversations.py",
        *sorted(Path("contracts").glob("*.json")),
        *Path("examples/m1-reproduction").glob("*.*"),
    ]
    data = dict(
        coverage="T01-T22 and T24-T27 offline. T21 manual window, T23 and paid provider runs excluded.",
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
        for case in CASES + [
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
                "scripts/m4_live.py",
                "scripts/verify_m4.py",
                "web/tests/m4_fixture.py",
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
    check_m4(work)
    data["browser"] = ["F09", "F10 offline", "T25", "T26 offline", "T26 settings", "T27 offline"]
    check_browser(work, data, root, tag, rev, save)


def check_m4(work):
    def read(name):
        return json.loads((work / (name + ".json")).read_text())

    checks = read("pytest")
    added = [result for name, result in checks.items() if name.startswith("tests/test_m4_")]
    if not added or any(r["assertions"] < 1 or r["status"] != "passed" for r in added):
        raise RuntimeError("An M4 case has no recorded passing assertion")
    upgrade = read("t24")
    settings = read("t26-settings-ui")
    if settings != dict(status="passed", transport="mock", models=3, probes=3, routes=2, auto_calls=0):
        raise RuntimeError("Incomplete T26 model configuration flow")
    directory = read("t25")
    profiles, probes, chat = (read(name + "-ui") for name in ("t25", "t26", "t27"))
    if not (
        upgrade["interrupted_rolled_back"]
        and upgrade["identity_mapping"] == {"old_agents": 2, "unique_profiles": 2, "names": 1}
        and upgrade["recovery_differences"] == ["budgets.frozen", "budgets.version"]
        and all(
            upgrade["recovery_comparison"][kind] > 0
            for kind in ("_charges", "tasks", "artifacts", "identities", "budgets")
        )
        and upgrade["denied"] >= 3
        and upgrade["before"]["tickets"] >= upgrade["denied"]
        and all(upgrade[x]["tickets"] == 0 for x in ("after", "legacy_locked", "restored"))
        and upgrade["before"]["watermark"] == upgrade["after"]["watermark"]
        and upgrade["before"]["revision"] == "0002"
        and upgrade["after"]["revision"] == "0006"
        and upgrade["before"]["records"]
        == upgrade["after"]["records"]
        == upgrade["legacy_locked"]["records"]
        and all(
            upgrade[where][k] == 1
            for where in ("before", "after", "restored")
            for k in ("unknown", "accepted", "frozen")
        )
    ):
        raise RuntimeError("Incomplete T24 upgrade or restoration")
    if not (
        directory["before"] == [1, 1]
        and directory["after"] == [403, 200]
        and directory["unrelated"] == 403
        and directory["distinct_roles"]
        and not directory["grants_created_by_binding"]
        and not profiles["errors"]
        and profiles["isolatedSessions"]
        and directory["old_lease_rejected"]
        and directory["second_worker_claimed"]
        and profiles["initialProjects"] == 0
        and profiles["profiles"] == profiles["disambiguated"] == 2
        and profiles["revoked"] == profiles["activeAfterRevocation"] == 1
    ):
        raise RuntimeError("Incomplete T25 participation evidence")
    if not (
        all(test["status"] == "passed" for test in (profiles, probes, chat))
        and probes["transport"] == chat["transport"] == "mock"
        and probes["caps"] == [4, 1]
        and probes["probes"] == 2
        and probes["revoked"] == 1
        and probes["auto_calls"] == chat["automatic_calls"] == chat["projects"] == 0
        and chat["wrong_identity_status"] == 404
        and chat["disconnect"]["post_attempts"] == 1
        and chat["disconnect"]["observed_turns"] == 2
        and chat["partial"]
        and chat["stop"] == "cancelled"
        and len(chat["dialogue"]) == 3
    ):
        raise RuntimeError("Incomplete T26 or T27 offline evidence")
    old, keep, new = (str(chat[k]) for k in ("a", "b", "corrected"))
    first, correction, recall = chat["dialogue"]
    answer = recall["answer"]
    if not (
        len({old, keep, new}) == 3
        and f"A={old} and B={keep}" in first["question"]
        and f"replace A with {new}" in correction["question"]
        and all(value not in recall["question"] for value in (old, keep, new))
        and f"A={new}, B={keep}" in answer
        and f"Turn 2: replace A with {new}" in answer
        and old not in answer
        and "marker.txt" in answer
        and "MAPLE" in answer
        and chat["attachment"]["sha256"] == hashlib.sha256(b"CHECKPOINT=MAPLE").hexdigest()
        and chat["disconnect"]["delivery"] == "committed-ack-dropped"
        and chat["disconnect"]["offline_ms"] > 0
        and all(len(chat["disconnect"][k]) == 64 for k in ("accepted_work_sha256", "receipt"))
    ):
        raise RuntimeError("Incomplete T27 correction, file or disconnect receipt")
    for name in [
        "participation",
        "chat-zoom",
        "map-zoom",
        *[f"{kind}-{w}" for w in WIDTHS for kind in ("home", "models", "chat", "map", "settings")],
    ]:
        if (work / f"m4-{name}.png").stat().st_size < 1000:
            raise RuntimeError("Missing M4 screenshot " + name)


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
    for case in CASES + [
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
