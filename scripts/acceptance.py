"""Run clean M0/M1 and offline M2/M3/M4/M5/M6 gates with the browser, two databases and per-case evidence."""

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
CASES = [f"T{i:02d}" for i in (*range(1, 23), *range(24, 49))]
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
    if "PLAYWRIGHT_BROWSERS_PATH" not in env and (ROOT / ".local/playwright").is_dir():
        env["PLAYWRIGHT_BROWSERS_PATH"] = str(ROOT / ".local/playwright")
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
        "CLOSURE_LEGACY_DISPATCH",
        "CLOSURE_PORTFOLIO_QUICK",
        "CLOSURE_ENGINEERING_CASE",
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
        "scripts/m4_planning_live.py",
        "scripts/m4_conversation_live.py",
        *sorted(Path("scripts").glob("m5*.py")),
        "scripts/verify_m5.py",
        *sorted(Path("scripts").glob("m6*.py")),
        "scripts/verify_m6.py",
        "scripts/portfolio_benchmark.py",
        "scripts/verify_portfolio.py",
        *sorted(Path("web/live").glob("portfolio*.ts")),
        *sorted(Path("backend/closure").rglob("*.py")),
        *sorted(Path("web/src").rglob("*.tsx")),
        *sorted(Path("web/src").rglob("*.ts")),
        *sorted(Path("web/src").rglob("*.css")),
        *sorted(Path("tests").glob("*.py")),
        "web/tests/portfolio_fixture.py",
        "examples/schema-cases.json",
        "scripts/verify_schedule.py",
        "scripts/schedule_benchmark.py",
        *sorted(Path("web/live").glob("team*.ts")),
        *sorted(Path("tests").glob("test_m5*.py")),
        *["tests/test_" + k + ".py" for k in ("teamwork", "optimizer", "engineering", "reproduction")],
        "tests/legacy_commission.py",
        "tests/legacy_work.py",
        "web/scripts/e2e.py",
        "web/tests/m4_fixture.py",
        *sorted(Path("web/tests").glob("*.ts")),
        "web/live/planning.paid.ts",
        "web/live/conversation.paid.ts",
        "web/live/planning.config.ts",
        *sorted(Path("tests").glob("test_m4_*.py")),
        "migrations/versions/0001_core.py",
        "migrations/versions/0002_schedule.py",
        "migrations/versions/0003_contract.py",
        "migrations/versions/0004_identities.py",
        "migrations/versions/0005_connections.py",
        "migrations/versions/0006_conversations.py",
        "migrations/versions/0007_commissions.py",
        "migrations/versions/0008_conversation_projects.py",
        "migrations/versions/0009_work.py",
        "migrations/versions/0010_portfolio.py",
        *sorted(Path("contracts").glob("*.json")),
        *Path("examples/m1-reproduction").glob("*.*"),
    ]
    data = dict(
        coverage="T01-T22 and T24-T48 offline. T21 manual window, T23, paid provider runs and T46 24h excluded.",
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
                "scripts/m4_planning_live.py",
                "scripts/m4_conversation_live.py",
                "scripts/verify_m4.py",
                "scripts/m5_live.py",
                "scripts/m5_guard.py",
                "scripts/m5_cases.py",
                "scripts/m5_series.py",
                "scripts/verify_m5.py",
                *[str(p) for p in sorted(Path("scripts").glob("m6*.py"))],
                "scripts/verify_m6.py",
                "scripts/portfolio_benchmark.py",
                "scripts/verify_portfolio.py",
                "web/tests/portfolio_fixture.py",
                "scripts/schedule_benchmark.py",
                "scripts/verify_schedule.py",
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
    check_m5(work)
    check_m6(work)
    data["browser"] = [
        "F09",
        "F10 offline",
        "T25",
        "T26 offline",
        "T26 settings",
        "T27 offline",
        "T28",
        "T29 offline",
        "T29 single-turn routing",
        "T30",
        "T30 delegation",
        "T30 conversation",
        "T30 conversation local",
        "T33 four fresh routes + revocation",
        "T39 study reporting and signoff",
        "T43 CEO and optional child creation after owner approval",
        "T44-T45 purpose-limited reuse and skill licenses",
        "T47 workspace, offline, loss of authority and five viewport recordings",
        "T48 two projects from conflict to owner signoff (synthetic)",
    ]
    check_browser(work, data, root, tag, rev, save)


def check_m6(work):
    for number in range(42, 49):
        gate = f"T{number}"
        evidence = json.loads((work.parent.parent / gate / work.name / "assertions.json").read_text())
        if not evidence or any(
            v["status"] != "passed"
            or v.get("gate") != gate
            or not v["checks"]
            or v["item"] != f"M6-{number - 41:02d}"
            for v in evidence
        ):
            raise RuntimeError(f"Missing {gate} verification")
    creation = json.loads((work / "t43-spawn-ui.json").read_text())
    if creation != dict(
        status="passed", choice="spawn", ownerAuthorization=True, runs=3, ceo=True, accepted=True
    ):
        raise RuntimeError("Incomplete T43 owner-approved autonomous creation")
    reuse = json.loads((work / "t44-45-ui.json").read_text())
    if reuse != dict(status="passed", versionRevoked=True, readOnly=True, invocations=1):
        raise RuntimeError("Incomplete T44/T45 UI flow")
    ui = json.loads((work / "t47-ui.json").read_text())
    if (
        ui["status"] != "passed"
        or ui["zoom"] != 2
        or ui["filtered"] != [1, 0, 1, 2]
        or not all(ui[k] is True for k in ("offline", "recovered", "missingUsageInjection", "revocation"))
        or {x["width"] for x in ui["viewportEvidence"] if x["keyboard"]} != set(WIDTHS)
    ):
        raise RuntimeError("Incomplete T47 recovery or keyboard coverage")
    flow = json.loads((work / "t48-ui.json").read_text())
    stamps = [
        flow["stamps"][key]
        for key in (
            "authorize-0",
            "authorize-1",
            "conflict",
            "responsibility",
            "advice",
            "kept",
            "ordered",
            "running",
            "delivered",
            "signed-0",
            "signed-1",
            "final",
        )
    ]
    if (
        flow["status"] != "passed"
        or flow["live"] is not False
        or stamps != sorted(stamps)
        or not flow["queue"]
    ):
        raise RuntimeError("Incomplete T48 dual project flow")
    for file in (
        "m4-spawn-choice.png",
        "m4-spawn-submission.png",
        "reuse-retrieval.png",
        "reuse-rights.png",
        "reuse-output.png",
        "t48-last.png",
        "t48-continuous.webm",
        "t47-zoom.png",
        *[f"t47-{w}.webm" for w in WIDTHS],
        *[f"t47-{part}-{w}.png" for part in ("home", "detail", "runs") for w in WIDTHS],
    ):
        with (work / file).open("rb") as stream:
            expected = bytes.fromhex("1a45dfa3" if file.endswith(".webm") else "89504e47")
            if stream.read(4) != expected or (work / file).stat().st_size < 1000:
                raise RuntimeError(f"Empty or invalid recording {file}")


def check_m5(work):
    results = {}
    case_dir = work.parent.parent
    for number in (*range(31, 42), 43):
        name = f"T{number}"
        evidence = json.loads((case_dir / name / work.name / "assertions.json").read_text())
        if not evidence or any(
            v["status"] != "passed" or v.get("gate") != name or not v["checks"] for v in evidence
        ):
            raise RuntimeError(f"Missing {name} verification")
        results[name] = len(evidence)

    def check_export(sample, expected_failures=0):
        version, data = sample["timings"]
        if (
            version != 1
            or len(data) != len(sample["runs"])
            or any(len(row) != 7 or type(row[4]) is not int or row[4] not in (0, 1) for row in data)
            or sum(row[4] for row in data) != expected_failures
            or [r[1] for r in data] != sorted(r[1] for r in data)
        ):
            raise RuntimeError("Invalid anonymous timing download")

    ids = set()
    rows = []
    for name in ("coordinator", "space", "agent", "manual"):
        item = json.loads((work / f"t33-{name}-ui.json").read_text())
        check_export(item)
        count = 6 if name == "coordinator" else 4
        if not (
            item["status"] == "passed"
            and item["transport"] == "mock"
            and item["route"] == name
            and item["redo"] == (name == "coordinator")
            and item["revoke"] == (name == "manual")
            and not item["single"]
            and item["planned"] == (0 if name == "manual" else 2)
            and item["executed"] == count
            and len(item["runs"]) == count // 2
            and set(item["providers"]) == {"openai", "deepseek"}
            and item["requests"]
            == len(set(item["turns"]))
            == 2 + item["planned"] + count + (3 if name == "coordinator" else 0)
            and len(item["proposals"]) == (3 if name == "manual" else 2)
            and set(item["checkpoint"]) >= {"prepared", "reviewed", "approved", "submitted", "accepted"}
            and (name != "manual" or {"revoked", "prevented", "reapproved"} <= set(item["checkpoint"]))
            and (name != "coordinator" or "revised" in item["checkpoint"])
        ):
            raise RuntimeError("Incomplete T33 " + name)
        keys = {item["application"], item["project"], *item["turns"], *item["runs"], *item["proposals"]}
        if ids & keys:
            raise RuntimeError("T33 did not start fresh")
        ids.update(keys)
        rows.append(item["reference"])
        for stage in ("input", "proposal", "consent", "table", "signed"):
            if (work / f"m4-team-{name}-{stage}.png").stat().st_size < 1000:
                raise RuntimeError("Missing T33 walkthrough")
    if any(r != [["A", "2", "0", "1010", "g"], ["B", "1", "1", "20", "g"]] for r in rows):
        raise RuntimeError("Mismatched T33 reference")
    human = json.loads((work / "t33-human-ui.json").read_text())
    if not (
        human["human"]
        and human["status"] == "passed"
        and human["checkpoint"]["assessed"] < human["checkpoint"]["accepted"]
        and human["reference"] == rows[0]
        and human["project"] not in ids
        and (work / "m4-team-human-required.png").stat().st_size > 1000
    ):
        raise RuntimeError("Missing T33 independent manual review")
    retried = json.loads((work / "t33-retry-ui.json").read_text())
    if not (
        retried["status"] == "passed"
        and retried["transport"] == "mock"
        and retried["planned"] == 0
        and retried["executed"] == 6
        and len(set(retried["runs"])) == 3
        and retried["checkpoint"]["corrected"] < retried["checkpoint"]["accepted"]
        and retried["reference"] == rows[0]
        and retried["project"] not in ids | {human["project"]}
        and (work / "m4-team-retry-notice.png").stat().st_size > 1000
    ):
        raise RuntimeError("Missing T33/T38 automatic correction and spent retry notice")
    check_export(human)
    check_export(retried, expected_failures=1)
    study = json.loads((work / "t39-study-ui.json").read_text())
    if not (
        study["status"] == "passed"
        and study["transport"] == "mock"
        and study["project"] not in ids | {human["project"], retried["project"]}
        and (study["rows"], study["matched"], study["derived"]) == (4, 3, 2)
        and study["excluded_unverified"]
        and study["approved"]
        and study["accepted"]
        and all((work / f"m4-team-study-{w}.png").stat().st_size > 1000 for w in (390, 1440))
    ):
        raise RuntimeError("Missing T39 research signoff and interpretation boundary")
    return results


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
        and upgrade["after"]["revision"] == "0010"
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
    check_commissions(work)
    for name in [
        "participation",
        "chat-zoom",
        "map-zoom",
        "draft-first",
        "manual-review",
        "plan-question",
        "plan-v1",
        "plan-v2",
        "plan-diff",
        "backup-quote",
        "managed-chat",
        "handoff",
        "plan-agent-question",
        "plan-agent-v1",
        "plan-space-question",
        "plan-space-v1",
        "approve",
        "applied",
        "local-verified",
        "chat-start",
        "chat-question",
        "chat-version",
        "chat-new",
        "chat-append-target",
        "chat-append-consent",
        "chat-append-result",
        "chat-report",
        "chat-review-1440-zoom",
        "chat-stale",
        "chat-rebase",
        *[f"chat-review-{w}" for w in WIDTHS],
        *[f"editor-{w}" for w in WIDTHS],
        *[f"{kind}-{w}" for w in WIDTHS for kind in ("home", "models", "chat", "map", "settings")],
    ]:
        if (work / f"m4-{name}.png").stat().st_size < 1000:
            raise RuntimeError("Missing M4 screenshot " + name)


def check_commissions(work):
    def read(name):
        return json.loads((work / (name + "-ui.json")).read_text())

    if read("t28") != dict(
        status="passed",
        previews=["proposal.submit"] * 4,
        writes=["intake.open", "proposal.submit"],
        modelCalls=0,
        projects=0,
        executions=0,
        revision=2,
    ):
        raise RuntimeError("Unexpected T28 writes or missing validation")
    if read("t29") != dict(
        status="passed",
        transport="mock",
        plans=4,
        clarifications=3,
        planningCalls=7,
        probes=1,
        executionCalls=0,
        changedName=True,
        commentRetained=True,
        history=True,
    ):
        raise RuntimeError("Incomplete T29 planning proof")
    if read("t29-route") != dict(
        status="passed",
        primary="deepseek",
        backup="openai",
        attempts=1,
        ceiling=7000,
        automatic=0,
        restored=True,
    ):
        raise RuntimeError("Incomplete T29 single-request routing proof")
    if read("t30-delegation") != dict(
        status="passed",
        transport="mock",
        chat="openai",
        planning="deepseek",
        calls=5,
        ceiling=29000,
        separate=True,
        receipts=1,
        verified=2,
        effects=0,
    ):
        raise RuntimeError("Missing managed chat to local execution proof")
    if read("t30-conversation") != dict(
        status="passed",
        transport="mock",
        sameThread=True,
        probes=1,
        dialogue=1,
        planning=5,
        projects=1,
        applications=2,
        verified=4,
        graph=2,
        effects=0,
        lostResponse=True,
        roundTrip=True,
    ):
        raise RuntimeError("Missing in-conversation project and append receipts")
    if read("t30-chat-local") != dict(
        status="passed",
        sameThread=True,
        modelCalls=0,
        projects=2,
        appends=2,
        staleBlocked=True,
        reviewedAgain=True,
        graph=[1, 3],
    ):
        raise RuntimeError("Missing private, offline re-review evidence")
    rows = json.loads((work.parent.parent / "T30" / work.name / "assertions.json").read_text())
    [upgrade] = [r["commission_upgrade"] for r in rows if "commission_upgrade" in r]
    [append] = [r["conversation_append"] for r in rows if "conversation_append" in r]
    if not (
        upgrade["before"]["revision"] == "0007"
        and upgrade["after"]["revision"] == "0010"
        and upgrade["before"]["records"] == upgrade["after"]["records"]
        and all(upgrade[k] for k in ("pending", "legacy", "append"))
        and append["proofs"] == 2
        and len(append["changes"]) == 2
        and append["original"]["project_id"] == append["receipt"]["project_id"]
        and append["original"]["operation"] == "create"
        and append["receipt"]["operation"] == "append"
        and append["prior"]["mappings"] == append["graph"]["mappings"]
        and len(append["graph"]["nodes"]) == 4
        and len(append["graph"]["edges"]) == 3
    ):
        raise RuntimeError("Invalid upgrade or additive graph proof")
    if read("t30") != dict(
        status="passed",
        readRecovery=2,
        requests=2,
        keys=1,
        receipts=1,
        projects=1,
        runs=2,
        verified=2,
        modelCalls=0,
        effects=0,
    ):
        raise RuntimeError("Incomplete T30 commit or execution proof")

    def proofs(gate):
        path = work.parent.parent / gate / work.name / "assertions.json"
        cases = json.loads(path.read_text())
        if not cases or any(
            not c["checks"]
            or c["gate"] != gate
            or c["actual"] != "passed"
            or len(c["input_sha256"]) != 64
            or not c["reproduce"]
            for c in cases
        ):
            raise RuntimeError("Missing case proof for " + gate)
        return [c["commission"] for c in cases if "commission" in c]

    upgrades = [
        item["upgrade"]
        for item in json.loads((work.parent.parent / "T28" / work.name / "assertions.json").read_text())
        if "upgrade" in item
    ]
    if (
        len(upgrades) != 1
        or upgrades[0]["before"]["revision"] != "0006"
        or upgrades[0]["after"] != upgrades[0]["before"] | dict(revision="0010", views=0)
        or upgrades[0]["old_client"] != 400
    ):
        raise RuntimeError("Missing T24/T28 dialogue cutover proof")
    drafts = proofs("T28")
    if (
        len(drafts) != 1
        or drafts[0]["before"] != drafts[0]["after"]
        or "/goal" not in drafts[0]["history"][-1]["diff"]
    ):
        raise RuntimeError("T28 draft history mismatch")
    plans = proofs("T29")
    if {p["mode"] for p in plans} != {"agent", "space", "coordinator"} or any(
        not p["v2"]["comment"]
        or "/project_name" not in p["v2"]["diff"]
        or len(p["calls"]) != 4
        or p["after"] != p["before"] | {"turns": 4, "_m2_calls": 4}
        for p in plans
    ):
        raise RuntimeError("T29 route, revision or pre-approval mismatch")
    commits = proofs("T30")
    faults = {p["point"]: p for p in commits if "point" in p}
    changes = {p["change"]: p for p in commits if "change" in p}
    races = {p["race"]: p for p in commits if "race" in p}
    sequences = [p for p in commits if "events" in p]
    if set(faults) != {
        "before_first_project",
        "before_commission_graph",
        "after_commission_graph",
        "commission_receipt",
        "before_guard",
        "publish",
    } or any(
        p["retried"]["counts"]["projects"] != 1 or p["retried"]["counts"]["runs"] for p in faults.values()
    ):
        raise RuntimeError("Incomplete T30 interrupted commit proof")
    if set(changes) != {
        "budget",
        "permission",
        "identity",
        "space",
        "pause",
        "digest",
        "expired",
        "manual_expiry",
    } or any(
        p["before"] != p["after"] or p["after"]["counts"]["projects"]
        for p in (*changes.values(), *faults.values())
    ):
        raise RuntimeError("A rejected T30 approval changed the runtime")
    if set(races) != {"save", "double", "lost"} or any(
        r["successes"] != (2 if name == "lost" else 1) or r["after"]["counts"]["projects"] != r["applied"]
        for name, r in races.items()
    ):
        raise RuntimeError("T30 approval conflict or idempotency mismatch")
    if (
        len(sequences) != 1
        or sequences[0]["events"][-1] != [sequences[0]["cursor"], "application.changed"]
        or sequences[0]["proposal"]["digest"] != sequences[0]["receipt"]["digest"]
        or {p["operation"] for p in commits if "operation" in p} != {"stats", "text_stats", "checklist"}
    ):
        raise RuntimeError("Missing T30 decision, receipt or worker proof")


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
