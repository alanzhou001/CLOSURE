"""Verify two independent M0 / M1 and offline M2/M3/M4 evidence trees for the current revision."""

import argparse
import json
import re

from acceptance import CASES, ROOT, check_m4, check_m5, digest, git


def read(path):
    return json.loads(path.read_text())


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def verify(revision, tag):
    require(re.fullmatch("[a-f0-9]{10}", tag), "Invalid run identifier")
    folder = ROOT / "evidence" / revision
    main = folder / "T15" / tag
    run = read(main / "run.json")
    require(run["revision"] == revision and run["run"] == tag, "Mismatched run")
    require(
        run["status"] == "passed" and all(c["exit_code"] == 0 for c in run["commands"]), "Failed gate"
    )
    for path, sha in run["inputs"].items():
        require(digest(ROOT / path) == sha, f"Input changed: {path}")
    results = read(main / "pytest.json")
    require(len(results) == run["pytest"] > 0, "Incorrect test count")
    require(
        sum(c["assertions"] for c in results.values()) == run["assertions"], "Assertion count changed"
    )
    recorded = set()
    for case in CASES + [
        "old_run_write",
        "review_input_race",
        "ttl_unresolved",
    ]:
        directory = folder / case / tag
        require(read(directory / "run.json") == run, f"Inconsistent manifest for {case}")
        checks = read(directory / "assertions.json")
        require(checks, f"Missing checks for {case}")
        for test in checks:
            name = test["test"]
            require(test["status"] == results[name]["status"] == "passed", name)
            require(len(test["checks"]) == results[name]["assertions"], name)
            recorded.add(name)
    require(recorded == set(results), "Unrecorded tests")
    browser = {name: read(main / name) for name in ("t16-f09.json", "t20-f10.json")}
    require(all(x["status"] == "passed" for x in browser.values()), "Missing F09 or F10")
    for suite in ("workspace", "transport", "identity", "revision", "approvals"):
        item = read(main / f"t14-{suite}.json")
        require(item["status"] == "passed" and item["suite"] == suite, suite)
        for image in item.pop("images"):
            require((main / image).stat().st_size > 0, image)
        browser[suite] = item
    check_m4(main)
    teams = check_m5(main)
    for name in (
        "t25-ui",
        "t26-ui",
        "t26-settings-ui",
        "t27-ui",
        "t28-ui",
        "t29-ui",
        "t29-route-ui",
        "t30-ui",
        "t30-delegation-ui",
        "t30-conversation-ui",
        "t30-chat-local-ui",
    ):
        browser[name] = read(main / (name + ".json"))
    # Database clocks and command IDs differ across independent instances.
    restart = read(main / "restart.json")
    require(restart.pop("postgres_start_before") != restart.pop("postgres_start_after"), "No PG restart")
    require(restart["before_restart"] == restart["after_restart"], "Restart changed business state")
    journey = read(main / "reproduction.json")
    for receipt in journey["receipts"]:
        receipt.pop("command_id")
    for control in journey["controls"]:
        for key in ("version", "cursor"):
            require(control["browser"][key] == control["cli_" + key], f"UI and CLI disagree on {key}")
    for row in journey["checkpoints"]:
        require(sum(row[k] for k in ("settled", "reserved", "available")) == 10, row["label"])
        require(0 <= row["unsettled"] <= row["reserved"], row["label"])
    print(
        f"{tag}: {len(results)} tests, {run['assertions']} assertion passes, {len(browser)} browser evidence records"
    )
    return {
        "inputs": run["inputs"],
        "teams": teams,
        "tests": sorted(results),
        "journey": journey,
        "m4_checks": {k: v for k, v in results.items() if k.startswith("tests/test_m4_")},
        "m4_restore": read(main / "t24.json")["recovery_comparison"],
        "participation": read(main / "t25.json"),
        "m4_identities": browser["t25-ui"],
        "connection_guards": browser["t26-ui"],
        "commissions": [
            browser[k]
            for k in (
                "t28-ui",
                "t29-ui",
                "t29-route-ui",
                "t30-ui",
                "t30-delegation-ui",
                "t30-conversation-ui",
                "t30-chat-local-ui",
            )
        ],
        "restart": restart,
        "browser": {k: v["status"] for k, v in browser.items()},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", nargs=2, metavar="run")
    first, second = parser.parse_args().runs
    require(first != second, "Two distinct runs are required")
    revision = git("rev-parse", "HEAD")
    a, b = (verify(revision, tag) for tag in (first, second))
    for key in a:
        require(a[key] == b[key], f"Mismatch in {key}")
    print(f"PASS {revision}: outputs, receipts, budget, restart, export counts and client cursors agree")
