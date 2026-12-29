"""Reconcile the authorized isolated T46/T48 recording, deliveries and every prior debit."""

import argparse
from collections import Counter
from pathlib import Path

from closure import code_case, crosscheck
from closure.core import digest, fingerprint, parse
from scripts.m4_live import check, read
from scripts.m5_guard import totals
from scripts.m6_guard import CAP, EXPECTED, LEDGER, LIMIT, journal
from scripts.verify_m5 import final_pair, price, reconcile


def window(root, folder):
    tally = read(folder / "counts.json")
    r = journal(root)
    i = tally["before"]["attempts"]
    j = tally["after"]["attempts"]
    check(
        0 <= i < j <= len(r)
        and totals(r[:i]) == tally["before"]
        and totals(r[:j]) == tally["after"]
        and digest(r[:j]) == tally["seal"]
        and all(x["trial"] == folder.name for x in r[i:j]),
        "Ledger window",
    )
    return r[i:j]


def cumulative(root):
    r = journal(root)
    estimate, unknown = 0, 0
    for name in {row["trial"] for row in r}:
        check((root / name).parent == root, "Trial path")
        rows = window(root, root / name)
        amounts, _ = reconcile(root / name, rows, False, projects=2)
        estimate += amounts["estimated_micro"]
        unknown += amounts["unresolved"]
    counts = totals(r)
    check(
        max(counts["deepseek"], counts["openai"]) <= CAP and counts["reserved_micro_usd"] <= LIMIT,
        "Exceeded grant",
    )
    return dict(**counts, estimated_micro=estimate, unresolved=unknown)


def verify(folder):
    root = folder.parent
    trial = read(folder / "trial.json")
    build = read(folder / "build.json")
    offline = build["offline"]
    check(build["inputs"] == digest(trial) and (offline or root == LEDGER), "Unapproved case")
    check(read(folder / "counts.json")["walkthrough"], "Incomplete walkthrough")
    entries = window(root, folder)
    cost, calls = reconcile(folder, entries, True, projects=2)
    check(
        Counter(t["model"] for t in entries) == EXPECTED
        and Counter(t["purpose"] for t in entries)
        == dict(
            probe=2,
            coordination=1,
            patch=1,
            inspect=1,
            **{
                "spawn-choice": 1,
                "study-tool": 1,
                "study-report": 1,
                "synthesis-tool": 1,
                "synthesis-report": 1,
            },
        ),
        "Scope or number of requests",
    )
    ui = read(folder / "t48-ui.json")
    checkpoints = [
        "authorize-0",
        "authorize-1",
        "conflict",
        "responsibility",
        "advice",
        "kept",
        "ordered",
        "running",
        "review",
        "delivered",
        "signed-0",
        "signed-1",
        "final",
    ]
    check(
        ui["status"] == "passed"
        and ui["live"] is (not offline)
        and ui["unchangedAfterRejection"]
        and ui["owner"] == dict(teamApprovals=2, consult=1, keep=1, order=1, accept=2)
        and list(ui["stamps"]) == checkpoints
        and list(ui["stamps"].values()) == sorted(ui["stamps"].values())
        and all((folder / f"m4-portfolio-{s}.png").stat().st_size > 1000 for s in checkpoints)
        and (folder / "continuous.webm").stat().st_size > 10000,
        "Missing UI or recording",
    )
    c = read(folder / "chain.json")
    check(
        len(c["applications"]) == len(c["projects"]) == len(c["intakes"]) == len(c["graphs"]) == 2
        and len(c["tasks"]) == len(c["reviews"]) == 4
        and len(c["runs"]) == 5,
        "Unexpected work",
    )
    check([s["data"]["receiver"] for s in c["intakes"]] == ["space", "agent"], "Intakes")
    research, engineering = c["applications"]
    held, opened, next_cycle = [read(folder / f"review-{part}.json") for part in ("held", "open", "next")]
    first = [a["data"]["task_ids"][0] for a in (research, engineering)]
    check(
        [held["slots"], opened["slots"], next_cycle["slots"]] == [0, 1, 1]
        and parse(held["at"]) <= parse(opened["at"]) <= parse(next_cycle["at"])
        and held["waiting"]
        and set(held["waiting"]) <= set(first)
        and opened["waiting"]
        == dict(
            zip(first, (research["data"]["project_id"], engineering["data"]["project_id"]), strict=True)
        )
        and next_cycle["remaining"] == first[:1]
        and any(
            {q["id"] for q in v["queue"] if q["state"] == "verifying"} == set(first) for v in ui["queue"]
        ),
        "Both projects must queue and one may advance after one seat opens",
    )
    check(
        any(
            s["data"]["family"] == "verification" and s["data"]["state"] == "resolved"
            for s in c["signals"]
        ),
        "Review contention was not observed",
    )
    ids = [a["id"] for a in (research, engineering)]
    check(
        set(ids) == set(ui["applications"]) and ui["order"] == engineering["data"]["project_id"],
        "UI identifiers",
    )
    active = [r for r in c["signals"] if r["data"]["family"] == "conflict"]
    [conflict] = active
    d = conflict["data"]
    expert = engineering["meta"]["work"]["assignments"][0]["identity_id"]
    check(
        d["identity_id"] == expert
        and d["state"] == "applied"
        and d["selected_id"] == ui["order"]
        and conflict["version"] >= 5
        and d["suggested_id"] in {a["data"]["project_id"] for a in c["applications"]}
        and all(s["held"] for s in d["subjects"])
        and d["watermark"] > 0,
        "Conflict changes",
    )
    check(not any(s["data"]["state"] == "open" for s in c["signals"]), "Unresolved coordination")
    [turn] = [t for t in c["turns"] if t["data"]["purpose"] == "coordination"]
    check(
        turn["id"] == d["turn_id"]
        and turn["data"]["signal_id"] == conflict["id"]
        and parse(turn["data"]["ended_at"]) <= parse(d["decision_at"]),
        "Recommendation basis",
    )
    [link] = c["delegations"]
    delegated = link["data"]
    check(
        delegated["choice"] == ui["delegation"]
        and delegated["choice"] in ("spawn", "self")
        and delegated["resume_task_id"] == delegated["parent_task_id"]
        and (delegated["choice"] == "spawn") == (delegated["principal_id"] != delegated["executor_id"]),
        "Unapproved delegation",
    )
    if delegated["choice"] == "spawn":
        [child] = [a["data"] for a in c["agents"] if a["id"] == delegated["executor_id"]]
        [spec] = [a["data"]["spec"] for a in c["agent_specs"] if a["id"] == child["current_spec_id"]]
        grants = [g["data"] for g in c["grants"] if g["data"]["principal_id"] == delegated["executor_id"]]
        check(
            child["parent_id"] == delegated["principal_id"]
            and child["depth"] == 1
            and not spec["limits"]["can_spawn"]
            and len(spec["tool_ids"]) == 1
            and grants
            and all(g["scope"] == dict(kind="task", id=delegated["child_task_id"]) for g in grants),
            "Broader child authority",
        )
    reported = ui["delivered"]
    check(
        len(reported["todos"]) == 2
        and {x["id"] for x in reported["todos"]} == set(ids)
        and {q["task_id"] for q in reported["queue"]} == {t["id"] for t in c["tasks"]}
        and all(q["state"] == "succeeded" for q in reported["queue"])
        and next(a["limit"] for a in reported["capacity"] if a["key"] == "review") == 1,
        "Panel mismatch",
    )
    billed = {entry["work"]: entry for entry in calls}
    check(len(reported["usage"]) == len(billed) == len(c["turns"]) == 10, "Usage count")
    for usage in reported["usage"]:
        charge = billed[digest(usage["turn_id"])]
        check(
            usage["reserved"] == charge["ceiling_micro_usd"]
            and usage["estimated"] == price(charge)
            and all(usage[k] == charge[k] for k in ("input_tokens", "output_tokens", "purpose")),
            "Usage mismatch",
        )
    checked = {}
    intervals = []
    for app, kind in zip((research, engineering), ("research", "engineering"), strict=True):
        pid = app["data"]["project_id"]
        meta = app["meta"]
        roles = meta["work"]["assignments"]
        check(
            app["data"]["delivery_state"] == "accepted"
            and [m["action"] for m in meta["decisions"]] == ["accept"]
            and roles[0]["identity_id"] == expert,
            "Missing independent acceptance",
        )
        runs = [r for r in c["runs"] if r["data"]["task_id"] in app["data"]["task_ids"]]
        dispatched = {
            r["id"]: r["data"] for r in c["turns"] if r["data"].get("application_id") == app["id"]
        }
        check(
            {r["turn_id"] for r in reported["usage"] if r["project_id"] == pid} == set(dispatched)
            and len(dispatched) == meta["work"]["calls"]
            and sum(x["ceiling_micro_usd"] for x in dispatched.values()) == meta["work"]["micro"],
            "Project budget or allocation",
        )
        for r in runs:
            role = next(a for a in roles if meta["mapping"][a["key"]] == r["data"]["task_id"])
            if role["identity_id"] == expert:
                intervals.append((parse(r["meta"]["started_at"]), parse(r["meta"]["ended_at"]), pid))
        sources, outputs = final_pair(c | dict(runs=runs), app, dispatched)
        a, b = [o["evidence"] for o in outputs]
        if kind == "research":
            spec = trial[kind]
            reference = crosscheck.study(spec["data"], spec["study"])
            check(
                a["script"]
                and a["rows"] == reference["rows"]
                and a["comparison"] == reference["comparison"]
                and a["rows"] == spec.get("reference", a["rows"])
                and sources[0]["meta"]["mcp"]["source"] == fingerprint(spec["data"]),
                "Study reproduction",
            )
        else:
            check(
                [item["host"]["host"] for item in (a, b)] == ["codex", "claude"]
                and all(
                    item["host"]["calls"] == 1
                    and item["host"]["bridge"]["completed"]
                    and item["host"]["status"] == "succeeded"
                    for item in (a, b)
                )
                and roles[1]["identity_id"] != expert
                and a["diff"] == b["diff"]
                and b["verdict"] == "approve"
                and code_case.passed(b["tests"]),
                "Patch, peer review or regression",
            )
        checked[kind] = dict(calls=len(dispatched), accepted=True, verified=True)
    intervals.sort()
    check(
        len(intervals) == 4
        and intervals[0][2] == ui["order"]
        and parse(d["decision_at"]) <= intervals[0][0]
        and all(p[1] <= q[0] for p, q in zip(intervals, intervals[1:])),
        "Overlapping expert or wrong order",
    )
    return dict(
        revision=build["revision"],
        offline=offline,
        projects=checked,
        expert_serial=True,
        delegation=delegated["choice"],
        cost=cost,
        owner=ui["owner"],
        all_attempts=cumulative(root),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("attempt", type=Path)
    print(verify(parser.parse_args().attempt.resolve()))
