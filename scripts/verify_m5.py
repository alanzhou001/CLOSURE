"""Read-only private evidence checks for the opt-in T31–T41 acceptance.

Include unsuccessful attempts in the budget, never only the best sample.
"""

import argparse
from collections import Counter
import json

from closure import crew_tools, code_case
from closure.contract import ROOT, VERSION
from closure.core import digest, fingerprint, parse
from scripts.m4_live import check, read, git
from scripts.m5_guard import (
    LEDGER,
    NANO,
    SOURCES,
    PER_CALL,
    RETURN,
    journal,
    totals,
    card,
    upper_micro,
    upper_total,
)

ROUTES = ("coordinator", "agent", "space", "manual")
REQUIRED = (*ROUTES, "changed", "single", "fault", "delegation", "fallback", "research", "engineering")


def price(row):
    if row.get("input_tokens") is None or row.get("output_tokens") is None:
        return None
    _, _, i, o = SOURCES[row["model"]]
    return (row["input_tokens"] * i + row["output_tokens"] * o + 999999) // 1000000


def reconcile(path, entries, passed, *, projects=1):
    result = (
        read(path / "usage.json")
        if (path / "usage.json").is_file()
        else {"calls": [], "ledger_entries": 0}
    )
    calls = result["calls"]
    by_work = {c["work"]: c for c in calls}
    if passed:
        check(
            len(entries) == len(calls) == len(by_work) == result["ledger_entries"]
            and result["projects"] == projects,
            "Incomplete usage evidence",
        )
        check(
            len({c["receipt"] for c in calls}) == len(calls) and all(c["receipt"] for c in calls),
            "Missing or duplicate receipts",
        )
    settled = unknown = pending = cost = 0
    for entry in entries:
        c = by_work.get(entry["work"])
        if c and c["matched"] and c["ledger"] == "confirmed" and price(c) is not None:
            check(
                all(
                    c[k] == entry[k]
                    for k in ("work", "request", "provider", "model", "ceiling_micro_usd", "connection")
                ),
                "Unmatched dispatch",
            )
            check(
                c["reported_model"] == c["model"]
                and (
                    c["state"] == "completed"
                    # A provider can return a metered response which the
                    # workbench rejects. Keep its cost, never count it as a pass.
                    or (
                        not passed
                        and c["state"] == "failed"
                        and c["reason"] in ("SCOPE_DENIED", "INVALID_INPUT", "BUDGET_EXCEEDED")
                    )
                )
                and c["provider"] == SOURCES[c["model"]][0],
                "Unapproved response",
            )
            check(
                all(type(c[k]) is int and c[k] >= 0 for k in ("input_tokens", "output_tokens"))
                and 0 < price(c) <= upper_micro(entry),
                "Unreconciled cost",
            )
            check(c["receipt"] and parse(c["ended_at"]) >= parse(c["started_at"]), "Time or receipt")
            settled += 1
            cost += price(c)
        else:
            unknown += 1
            pending += upper_micro(entry)
    check(not passed or not unknown, "Unknown usage in successful chain")
    return dict(
        settled=settled,
        unresolved=unknown,
        estimated_micro=cost,
        conservative_micro=cost + pending,
    ), calls


def final_pair(c, app, dispatched):
    m = app["meta"]
    tasks = {t["id"]: t for t in c["tasks"]}
    runs = {r["id"]: r for r in c["runs"]}
    artifacts = {x["id"]: x for x in c["artifacts"]}
    for art in artifacts.values():
        check(
            fingerprint(art["body"]) == art["data"]["sha256"] and art["data"]["available"],
            "Invalid artifact",
        )
    check(len(m["mapping"]) == len(m["work"]["assignments"]) == 2, "Unexpected graph")
    outputs = []
    sources = []
    for role in m["work"]["assignments"]:
        task = tasks[m["mapping"][role["key"]]]
        run = runs[task["meta"]["accepted_run_id"]]
        checks = [r for r in c["reviews"] if r["data"]["request"]["target_run_id"] == run["id"]]
        check(
            len(checks) == 1
            and checks[0]["data"]["status"] == "pass"
            and checks[0]["data"]["checks"]
            and checks[0]["data"]["request"]["reviewer_id"]
            not in (run["data"]["agent_id"], role["identity_id"], run["data"]["worker_id"]),
            "Self-review",
        )
        check(
            task["data"]["state"] == "succeeded"
            and not task["data"]["stale"]
            and run["data"]["task_id"] == task["id"]
            and run["data"]["agent_id"] == task["data"]["assigned_agent_id"],
            "Stale or unrelated task",
        )
        meta = run["meta"]
        check(
            meta["tool_digest"] and meta["tool_receipt"] and meta["method"] == role["method"],
            "Wrong capability",
        )
        for tid in meta["turn_ids"]:
            d = dispatched[tid]
            check(
                d["run_id"] == run["id"]
                and d["application_id"] == app["id"]
                and d["dispatched"]
                and all(
                    d[n] == role[n] for n in ("connection_id", "connection_version", "model", "provider")
                ),
                "Unapproved routing",
            )
        [ref] = run["data"]["result_refs"]
        art = artifacts[ref["id"]]
        result = crew_tools.unpack(art["body"])
        check(
            art["data"]["run_id"] == run["id"]
            and any(
                ev.get("sha256") == art["data"]["sha256"]
                and all(ev[k] == ref[k] for k in ("id", "kind", "version"))
                for ev in checks[0]["data"]["request"]["evidence"]
            )
            and result["receipt"] == meta["tool_receipt"]
            and result["method"] == role["method"],
            "Artifact not bound to this tool",
        )
        outputs.append(result)
        sources.append(run)
    check({t for r in runs.values() for t in r["meta"]["turn_ids"]} == set(dispatched), "Orphan request")
    a_run, b_run = sources
    event = next(x for x in m["inbox"] if x["run_id"] == b_run["id"])
    timeline = [
        parse(event[k]) for k in ("received_at", "read_at", "accepted_at", "replied_at", "verified_at")
    ]
    check(
        timeline == sorted(timeline)
        and event["source_run"] == a_run["id"]
        and event["artifact"]["id"] == a_run["data"]["result_refs"][0]["id"]
        and event["reply"]["id"] == b_run["data"]["result_refs"][0]["id"]
        and event["channel"] == app["data"]["team_id"]
        and parse(m["decisions"][-1]["at"]) >= timeline[-1],
        "Missing or reordered handoff",
    )
    check(
        len({r["meta"]["workspace"] for r in runs.values() if "workspace" in r["meta"]})
        == sum(r["data"]["state"] == "succeeded" for r in runs.values()),
        "Workspace reuse",
    )
    check(not tasks[b_run["data"]["task_id"]]["data"]["required_inputs"], "B read source directly")
    return sources, outputs


def ui_attempts(c, app, turns, scenario):
    """An extra model call is permitted only inside a distinct, explained attempt."""
    m = app["meta"]
    causes = Counter()
    linked = []
    reviews = {r["data"]["request"]["target_run_id"]: r["data"]["status"] for r in c["reviews"]}
    roles = m["work"]["assignments"]
    for role in roles:
        tid = m["mapping"][role["key"]]
        task = next(t for t in c["tasks"] if t["id"] == tid)
        prior = task["data"]["supersedes_id"]
        if prior:
            check(
                scenario == "coordinator"
                and any(h.get("replaced") == {prior: tid} and h["why"] == RETURN for h in m["history"]),
                "Missing supersession",
            )
        runs = [r for r in c["runs"] if r["data"]["task_id"] in (tid, prior)]
        check(
            1 <= len(runs) <= 2
            and runs[-1]["id"] == task["meta"]["accepted_run_id"]
            and len({r["id"] for r in runs}) == len(runs),
            "Duplicate or unaccepted final run",
        )
        spent = 0
        for i, run in enumerate(runs):
            meta, data = run["meta"], run["data"]
            ids = meta["turn_ids"]
            involved = [turns[key] for key in ids]
            spent += len(ids)
            linked.extend(ids)
            steps = [t["meta"]["step"] for t in involved]
            check(
                meta["method"] == role["method"]
                and steps in (["request"], ["request", "report"])
                and all(
                    t["data"]["run_id"] == run["id"]
                    and t["data"]["application_id"] == app["id"]
                    and t["data"]["purpose"] == "execution"
                    and all(
                        t["data"][k] == role[k]
                        for k in ("connection_id", "connection_version", "model", "provider")
                    )
                    for t in involved
                ),
                "Unapproved attempt",
            )
            if i + 1 == len(runs):
                check(data["state"] == "succeeded" and len(steps) == 2, "Incomplete work")
                break
            other = runs[i + 1]
            check(parse(meta["ended_at"]) <= parse(other["meta"]["started_at"]), "Overlapping retry")
            if data["state"] == "failed":
                check(
                    data["error_code"] == "INVALID_INPUT"
                    and not data["result_refs"]
                    and run["id"] not in reviews
                    and data["attempt"] < other["data"]["attempt"],
                    "Unexplained or unresolved retry",
                )
                if steps[-1] == "report":
                    check(
                        any(
                            h.get("event") == run["id"]
                            and h.get("task_id") == tid
                            and h.get("why") == crew_tools.REPORT_RETRY
                            for h in m["history"]
                        ),
                        "Missing format feedback",
                    )
                causes["invalid_response"] += 1
            elif reviews.get(run["id"]) == "fail":
                check(
                    data["state"] == "succeeded"
                    and any(x.get("task_id") == tid and x["why"] for x in m["history"]),
                    "Missing verifier feedback",
                )
                causes["verification"] += 1
            else:
                check(
                    scenario == "coordinator"
                    and reviews.get(run["id"]) == "pass"
                    and role["method"] == "synthesis"
                    and data["task_id"] == prior
                    and other["data"]["task_id"] == tid
                    and any(
                        d["action"] == "return"
                        and d["task_id"] == prior
                        and d["comment"] == RETURN
                        and parse(meta["ended_at"])
                        <= parse(d["at"])
                        <= parse(other["meta"]["started_at"])
                        for d in m["decisions"]
                    ),
                    "Duplicate work without a return",
                )
                causes["owner_return"] += 1
        check(spent <= role["calls"] and spent * PER_CALL <= role["micro"], "Role budget")
    expected = {k for k, t in turns.items() if t["data"]["purpose"] == "execution"}
    check(
        len(linked) == len(expected)
        and set(linked) == expected
        and causes["owner_return"] == int(scenario == "coordinator")
        and len(c["runs"]) == len(roles) + sum(causes.values()),
        "Extra execution or missing return",
    )
    return dict(causes)


def verify_chain(path, scenario, entries, calls, offline):
    c = read(path / "chain.json")
    trial = read(path / "trial.json")
    for k in ("intakes", "projects", "missions", "graphs", "applications", "teams"):
        check(len(c[k]) == 1, "Expected one " + k)

    def one(k):
        return c[k][0]

    app = one("applications")
    a, m = app["data"], app["meta"]
    check(
        a["project_id"] == one("projects")["id"] == one("graphs")["data"]["project_id"]
        and a["team_id"] == one("teams")["id"]
        and a["mission_id"] == one("missions")["id"]
        and a["intake_id"] == one("intakes")["id"],
        "Incorrect business links",
    )
    check(
        one("missions")["data"]["complete"]
        and a["delivery_state"] == "accepted"
        and m["decisions"][-1]["action"] == "accept",
        "Missing user decision",
    )
    props = c["proposals"]
    last = props[-1]
    draft = last["meta"]["draft"]
    work = m["work"]
    check(
        a["proposal_id"] == last["id"]
        and last["data"]["state"] == "applied"
        and last["meta"]["baseline"]["work"] == work,
        "Substituted schedule",
    )
    queue = draft["orchestration"]
    runs = c["runs"]
    turns = {t["id"]: t for t in c["turns"]}
    dispatched = {t["id"]: t["data"] for t in c["turns"] if t["data"]["purpose"] == "execution"}
    check({digest(t) for t in turns} == {x["work"] for x in entries}, "Lost turn")
    reports = {
        digest(tid)
        for tid, t in turns.items()
        if t["data"]["model"] == NANO
        and t["data"]["purpose"] == "execution"
        and t["meta"]["step"] == "report"
    }
    check(
        {item["work"] for item in calls if "response_format" in item["fields"]} == reports,
        "Structured reports used at an unexpected step",
    )
    check(
        work["calls"] <= queue["max_calls"]
        and work["micro"] <= queue["max_micro_usd"]
        and len(dispatched) * PER_CALL <= work["micro"]
        and len(dispatched) <= work["calls"],
        "Scope overflow",
    )
    failed = [
        r["data"]["request"]["target_run_id"] for r in c["reviews"] if r["data"]["status"] == "fail"
    ]
    browser = scenario in (*ROUTES, "changed", "single")
    causes = ui_attempts(c, app, turns, scenario) if browser else {}
    check(
        len(failed) == int(scenario == "fault") + causes.get("verification", 0),
        "Unexpected check failure",
    )
    sources, outputs = final_pair(c, app, dispatched)
    first, second = outputs
    if "sample" in trial:
        sample = trial["sample"]
        rows = [
            [v["group"], str(v["n"]), str(v["missing"]), v["delta"], v["unit"]]
            for v in first["evidence"]["rows"]
        ]
        check(
            rows == sample["reference"] and second["value"] == first["value"] == rows[0][3],
            "Wrong grouped result",
        )
        expected = []
        for _, n, missing, delta, _ in sample["reference"]:
            sign = "up" if int(delta) > 0 else "down" if int(delta) < 0 else "flat"
            coverage = "gap" if int(missing) else "full"
            expected.append(sign + "/" + coverage if int(n) else "empty")
        check(first["signals"] == second["signals"] == expected, "Wrong row or missingness")
        check(
            draft["material"]["text"] == sample["csv"]
            and queue["columns"] == sample["columns"]
            and sources[0]["meta"]["mcp"]["source"] == fingerprint(sample["csv"]),
            "Input drift",
        )
    if scenario != "engineering":
        check(
            second["evidence"]["references"] == [crew_tools.projection(first)],
            "Wrong authorized projection",
        )
        for run, output in zip(sources, outputs, strict=True):
            response = turns[run["meta"]["turn_ids"][-1]]["meta"]["answer"]
            check(
                crew_tools.unpack(response)
                == {k: output[k] for k in ("receipt", "finding", "value", "signals") if k in output},
                "Answer changed after dispatch",
            )
    execution = [x for x in calls if x["purpose"] == "execution"]
    cost = sum(price(x) for x in execution)
    waiting = sum(r["meta"].get("queue_ms", 0) for r in runs)
    tools = sum(r["meta"].get("tool_us", 0) for r in runs)
    elapsed = round(
        1000 * (max(parse(r["meta"]["ended_at"]) for r in runs) - parse(a["applied_at"])).total_seconds()
    )
    providers = sorted({d["provider"] for d in dispatched.values()})
    if scenario not in ("single", "fallback"):
        check(
            providers == ["deepseek", "openai"] and len({r["data"]["agent_id"] for r in sources}) == 2,
            "Two providers must perform distinct work",
        )
    summary = dict(
        rework_causes=causes,
        execution_calls=len(execution),
        execution_micro=cost,
        providers=providers,
        elapsed_ms=elapsed,
        queue_ms=waiting,
        tool_us=tools,
        repeated=len(runs) - 2 - int(scenario == "delegation"),
        checks=len(c["reviews"]),
        attempts=len(calls),
        handoffs=len(m["inbox"]),
        source=draft["material"]["sha256"],
        answer=digest(second),
        business=digest([app["id"], a["project_id"], a["team_id"]]),
    )
    if scenario in (*ROUTES, "changed", "single"):
        ui = read(path / "t33-ui.json")
        route = trial["route"]
        check(
            ui["status"] == "passed"
            and ui["route"] == draft["receiver"] == route
            and ui["transport"] == ("team-offline" if offline else "team-guarded")
            and len(props) == (3 if scenario == "manual" else 2)
            and all(q["data"]["state"] == "returned" for q in props[:-1]),
            "UI proposal reception",
        )
        check(
            ui["project"] == a["project_id"]
            and ui["application"] == app["id"]
            and set(ui["runs"]) == {r["id"] for r in runs}
            and set(ui["turns"]) == set(turns)
            and set(ui["proposals"]) == {p["id"] for p in props},
            "UI and server differ",
        )
        check(
            props[0]["meta"]["draft"]["orchestration"]["until"] != queue["until"]
            and ui["planned"]
            == sum(x["purpose"] == "planning" for x in calls)
            == (0 if route == "manual" else 2)
            and ui["executed"] == len(execution)
            and ui["executed"] == sum(len(r["meta"]["turn_ids"]) for r in runs)
            and 4 <= ui["executed"] <= 8
            and not ui.get("human")
            and work["calls"] == 8
            and work["micro"] == 40000,
            "UI authority or billed planning",
        )
        check((path / "continuous.webm").stat().st_size > 10000, "Continuous recording")
        points = ui["checkpoint"]
        check(
            list(points.values()) == sorted(points.values())
            and ui["reference"] == trial["sample"]["reference"],
            "Incorrect UI result",
        )
        if scenario == "manual":
            check(
                points["revoked"] < points["prevented"] < points["reapproved"] < points["approved"],
                "Revoke",
            )
        if scenario == "coordinator":
            answers = [x["meta"]["answer"] for x in turns.values() if x["data"]["purpose"] == "dialogue"]
            check(
                len(answers) == 3
                and all(
                    t["data"]["connection_id"]
                    == work["assignments"][int(t["data"]["purpose"] == "dialogue")]["connection_id"]
                    for t in turns.values()
                    if t["data"]["purpose"] in ("dialogue", "planning")
                )
                and [r["provider"] for r in work["assignments"]] == ["deepseek", "openai"]
                and all(r["route"] == "primary" for r in work["assignments"])
                and not queue["allow_backup"]
                and queue["columns"][1] in answers[-1]
                and m["decisions"][0]["action"] == "return"
                and m["decisions"][0]["comment"] == RETURN
                and "未补齐缺失项" in second["finding"],
                "CEO correction or owner rework",
            )
        if scenario == "single":
            check(
                queue["mode"] == "solo"
                and len({q["identity_id"] for q in work["assignments"]}) == 1
                and len(providers) == 1,
                "Baseline expected one actor",
            )
        summary.update(
            ui_ms=points["accepted"],
            user_edits=1 + int(scenario == "manual"),
            scope=digest(
                [
                    queue["max_calls"],
                    queue["max_micro_usd"],
                    queue["retries"],
                    sorted(v["text"] for v in draft["criteria"]),
                    [q["tool"] for q in work["assignments"]],
                ]
            ),
        )
    else:
        view = read(path / "delivery.json")
        check(
            view["trace"]
            and view["timing"]
            and view["summary"]
            and view["estimated_micro"] == cost
            and view["state"] == "submitted"
            and read(path / "owner.json")["state"] == "accepted",
            "Missing report",
        )
        if scenario == "fault":
            wrong = read(path / "fault.json")
            response = turns[runs[1]["meta"]["turn_ids"][-1]]["meta"]["answer"]
            original = crew_tools.unpack(response)
            check(
                digest(original) == wrong["original"] != wrong["wrong"]
                and original["value"] == second["value"]
                and original["signals"] == second["signals"]
                and original["receipt"] == wrong["receipt"] == runs[1]["meta"]["tool_receipt"]
                and failed == [runs[1]["id"]]
                and len(m["history"]) == 1
                and [r["meta"]["method"] for r in runs] == ["compare", "synthesis", "synthesis"]
                and view["tasks"][1]["rounds"] == 2
                and view["tasks"][1]["feedback"],
                "Uncontrolled rework",
            )
        elif scenario == "delegation":
            check(
                [r["data"]["state"] for r in runs] == ["yielded", "succeeded", "succeeded"]
                and not runs[0]["data"]["lease_until"]
                and runs[2]["data"]["segment_kind"] == "resume"
                and len(c["delegations"]) == 1
                and one("delegations")["data"]["state"] == "released"
                and view["timing"]["peak"] == 1,
                "Delegation overlap",
            )
        elif scenario == "fallback":
            check(
                read(path / "denied.json")["code"] == "SCOPE_DENIED"
                and sorted(Counter(t["connection"] for t in calls).values()) == [1, 7]
                and providers == ["openai"]
                and queue["mode"] == "solo"
                and len({r["identity_id"] for r in work["assignments"]}) == 1
                and len({r["data"]["agent_id"] for r in sources}) == 1
                and all(r["route"] == "backup" for r in work["assignments"])
                and sum(t["meta"].get("step") == "reprobe" for t in turns.values()) == 2,
                "Billing isolation",
            )
        elif scenario == "research":
            check(
                first["evidence"]["rows"] == trial["reference"]
                and first["evidence"]["script"]
                and first["evidence"]["comparison"]
                and sources[0]["meta"]["mcp"]["source"] == fingerprint(trial["data"]),
                "Research evidence",
            )
        elif scenario == "engineering":
            check(
                [v["evidence"]["host"]["host"] for v in outputs] == ["codex", "claude"]
                and all(
                    v["evidence"]["host"]["calls"] == 1
                    and v["evidence"]["host"]["bridge"]["completed"]
                    and v["evidence"]["host"]["status"] == "succeeded"
                    for v in outputs
                )
                and first["evidence"]["diff"] == second["evidence"]["diff"]
                and second["evidence"]["verdict"] == "approve"
                and code_case.passed(second["evidence"]["tests"]),
                "Engineering evidence",
            )
    if (path / "series.json").exists() or (path / "workspace.json").exists():
        from scripts.m5_series import verify

        summary["series"] = verify(path)
    else:
        check(sum(c["purpose"] == "probe" for c in calls) == 2, "Missing connection checks")
    return summary


def paired_checks(paths, scenarios):
    """Two cross-checks on existing trials, with no extra run or charge counted."""
    manual, fault, solo = (scenarios[k] for k in ("manual", "fault", "fallback"))
    check(
        manual["source"] == solo["source"] != fault["source"]
        and manual["answer"] != fault["answer"]
        and solo["providers"] == ["openai"]
        and fault["providers"] == ["deepseek", "openai"],
        "Paired control drift",
    )

    def settings(k):
        chain = read(paths[k] / "chain.json")
        draft = chain["proposals"][-1]["meta"]["draft"]
        policy = draft["orchestration"]
        sample = read(paths[k] / "trial.json")["sample"]
        return (
            draft["goal"],
            draft["criteria"],
            [(q["objective"], q["method"], q["covers"], q["depends_on"]) for q in draft["tasks"]],
            policy["columns"],
            policy["max_calls"],
            policy["max_micro_usd"],
            [r["tool"] for r in chain["applications"][0]["meta"]["work"]["assignments"]],
        ), sample

    common, a = settings("manual")
    modified, c = settings("fault")
    single, original = settings("fallback")
    check(
        common == modified == single
        and original == a
        and c["csv"].startswith(a["csv"])
        and c["reference"][1:] == a["reference"][1:]
        and c["reference"][0][3] != a["reference"][0][3]
        and c["reference"][0][3] not in modified[2][1][0],
        "Paired goals, input, authorization, task or evidence changed",
    )
    return dict(changed_input_and_verification_retry="fault", solo_and_reprobe="fallback")


def report(root, offline, revision, *, partial=False, paired=False):
    check(len(revision) == 40 and all(c in "0123456789abcdef" for c in revision), "Revision")
    card()
    check((root / "attempts.jsonl").is_file(), "No ledger")
    rows = journal(root)
    scenarios = {}
    failures = []
    receipts = []
    start = 0
    estimates = 0
    held = 0
    paths = {}
    for path in sorted(root.glob("attempt-*"), key=lambda p: int(p.name.rsplit("-", 1)[1])):
        counts = read(path / "counts.json")
        build = read(path / "build.json")
        name = build["scenario"]
        check(name in REQUIRED and build["offline"] == offline, "Scope mismatch")
        end = counts["after"]["attempts"]
        check(
            start <= end <= len(rows)
            and counts["before"] == totals(rows[:start])
            and counts["after"] == totals(rows[:end])
            and counts["prefix"] == digest(rows[:end]),
            "Counter rollback",
        )
        entries = rows[start:end]
        check(all(r["trial"] == path.name for r in entries), "Attempt boundaries")
        start = end
        paid, calls = reconcile(path, entries, counts["completed"])
        receipts.extend(c["receipt"] for c in calls if c["receipt"])
        estimates += paid["estimated_micro"]
        held += paid["conservative_micro"]
        if not counts["completed"] or build["revision"] != revision:
            failures.append(
                dict(
                    scenario=name,
                    revision=build["revision"],
                    completed=counts["completed"],
                    duration_ms=counts["duration_ms"],
                    attempts=len(entries),
                    **paid,
                )
            )
            continue
        check(build["version"] == VERSION, "Different contract")
        if name not in ("engineering", "research"):
            cohort = read(root / f"samples-{revision}.json")
            sample = {"changed": "c", "fault": "c", "delegation": "b"}.get(name, "a")
            check(read(path / "trial.json")["sample"] == cohort[sample], "Unexpected trial input")
        try:
            data = verify_chain(path, name, entries, calls, offline)
        except Exception as exc:
            raise RuntimeError("Check " + path.name) from exc
        scenarios[name] = dict(**data, **paid, wall_ms=counts["duration_ms"])
        paths[name] = path
    check(
        start == len(rows) and len(receipts) == len(set(receipts)),
        "Unattributed calls or duplicate receipts",
    )
    paired_proof = None
    if paired:
        check(
            not partial and set(scenarios) == set(REQUIRED) - {"single", "changed"},
            "Paired trials incomplete",
        )
        seed = read(root / f"samples-{revision}.json")
        check(
            seed["a"]["columns"] != seed["b"]["columns"]
            and seed["a"]["reference"][0][3] != seed["b"]["reference"][0][3]
            and seed["a"]["columns"] == seed["c"]["columns"],
            "Distinct tables required",
        )
        paired_proof = paired_checks(paths, scenarios)
    elif not partial:
        check(set(scenarios) == set(REQUIRED), "Missing verified run")
    if set(ROUTES) <= set(scenarios):
        for field, size in [("business", 4), ("scope", 1), ("source", 1)]:
            check(len({scenarios[k][field] for k in ROUTES}) == size, "Four-entry mismatch " + field)
    if {"manual", "changed", "single", "delegation"} <= set(scenarios):
        demo = scenarios["manual"]
        seed = read(root / f"samples-{revision}.json")
        check(
            demo["source"] == scenarios["single"]["source"] != scenarios["changed"]["source"]
            and demo["scope"] == scenarios["single"]["scope"] == scenarios["changed"]["scope"]
            and demo["answer"] != scenarios["changed"]["answer"]
            and seed["a"]["columns"] == seed["c"]["columns"] != seed["b"]["columns"]
            and seed["a"]["reference"][0][3] != seed["c"]["reference"][0][3],
            "Control drift",
        )
        goals = []
        for key, sample in [("manual", "a"), ("changed", "c"), ("delegation", "b")]:
            check(read(paths[key] / "trial.json")["sample"] == seed[sample], "Unsealed sample")
            if key != "delegation":
                goals.append(
                    read(paths[key] / "chain.json")["proposals"][-1]["meta"]["draft"]["tasks"][1][
                        "objective"
                    ]
                )
        check(
            goals[0] == goals[1] and seed["c"]["reference"][0][3] not in goals[1],
            "B saw the answer early",
        )
    return dict(
        revision=revision,
        transport="simulated" if offline else "guarded",
        cumulative=totals(rows),
        maximum_micro=upper_total(rows),
        cost_estimate_micro=estimates,
        upper_including_unknown_micro=held,
        scenarios=scenarios,
        paired_checks=paired_proof,
        previous=failures,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--partial", action="store_true")
    parser.add_argument(
        "--paired",
        action="store_true",
        help="Require nine projects and both joint controls. Does not certify the eleven independent trials.",
    )
    parser.add_argument("--revision", default=git("rev-parse", "HEAD"))
    kwargs = parser.parse_args()
    output = report(
        ROOT / ".evidence/m5-rehearsal" if kwargs.offline else LEDGER,
        kwargs.offline,
        kwargs.revision,
        partial=kwargs.partial,
        paired=kwargs.paired,
    )
    print(json.dumps(output, ensure_ascii=False, indent=2))
