"""Additional owner-API acceptance cases on a freshly paired team workbench."""

from datetime import datetime, timedelta, UTC
import subprocess
import sys
import time

import httpx

from closure import code_case, crew_tools, model_access
from closure.client import Client
from closure.core import digest, fingerprint, stamp, uid
from scripts.m4_live import check, read, write
from scripts.m5_guard import FLASH, NANO, PER_CALL, ROLES, goal


def prepare_case(name, path):
    if name == "engineering":
        case = code_case.lock(path)
        spec = read(path.with_name("assignment.json"))
        check(
            set(spec) == {"objectives", "seal"} and spec["seal"] == digest(case), "Review the case digest"
        )
        result = dict(
            engineering=code_case.check(case),
            case={k: case[k] for k in ("file", "source", "public")},
            objectives=spec["objectives"],
        )
    else:
        result = read(path)
        check(set(result) == {"study", "data", "objectives", "reference"}, "Unexpected public study")
        crew_tools.reproduce(result["data"], result["study"])
    check(
        len(result["objectives"]) == 2
        and all(type(s) is str and 1 <= len(s) <= 250 for s in result["objectives"]),
        "Two public assignment texts needed",
    )
    return result


def wait_for(get, ready, seconds=70):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        record = get()
        if ready(record):
            return record
        time.sleep(0.35)
    raise RuntimeError("Owner observation timed out")


def setup(user, trial, profile=None, *, roles=ROLES, hours=1):
    # A later project in the same paid test account reuses only the two
    # verified connections. No second account, probe replay or ledger reset.
    if profile:
        current = user.get("models")["connections"]
        check(
            {s["connection_id"] for s in current} == set(profile["links"])
            and all(s["usable"] and not s["held_calls"] and not s["held_micro_usd"] for s in current),
            "Previous account was replaced or still busy",
        )
        if trial["route"] != "engineering":
            return profile["people"], profile["until"]
        engineers = []
        for i, (label, role) in enumerate([("砺行", "工程开发"), ("清鉴", "代码审阅")]):
            person = user.command("identity.create", dict(name=label, role=role, coordinator=False))[
                "resource"
            ]
            user.command(
                "identity.route",
                dict(identity_id=person["id"], primary_id=profile["links"][1 - i], backup_id=None),
                person["version"],
            )
            engineers.append(person["id"])
        return engineers, profile["until"]

    route = trial["route"]
    end = datetime.now(UTC) + timedelta(hours=hours)
    billing = user.command(
        "account.configure", dict(max_calls=24, max_micro_usd=120000, enabled=True, expires=stamp(end))
    )["resource"]
    handles = {x["provider"]: x["credential_ref"] for x in user.get("models")["keys"]}
    providers = [NANO, NANO] if route == "fallback" else [FLASH, NANO]
    if route == "engineering":
        providers.reverse()
    people = []
    links = []
    for i, (name, role) in enumerate(roles.items()):
        model = providers[i]
        connection = user.command(
            "connection.configure",
            dict(
                connection_id=None,
                alias="公开试验" + str(i + 1),
                model=model,
                credential_ref=handles[model_access.CATALOG[model].provider],
                rates=model_access.RATE_CARD,
                account_version=billing["version"],
                max_calls=1 if not i and route == "fallback" else 12,
                max_micro_usd=60000,
            ),
        )["resource"]
        cid = connection["id"]
        links.append(cid)
        probe = user.command(
            "connection.probe", dict(connection_id=cid, ceiling_micro_usd=PER_CALL), connection["version"]
        )["resource"]["id"]
        turn = wait_for(
            lambda: user.get("resources/turns/" + probe),
            lambda t: t["data"]["state"] in ("completed", "failed", "unknown", "cancelled"),
        )
        check(turn["data"]["state"] == "completed", "Failed probe")
        if route == "engineering":
            role = ["工程开发", "代码审阅"][i]
        people.append(
            user.command("identity.create", dict(name=name, role=role, coordinator=i == 0))["resource"]
        )
    for i, p in enumerate(people):
        user.command(
            "identity.route",
            dict(
                identity_id=p["id"],
                primary_id=links[i],
                backup_id=links[1] if (not i and route == "fallback") else None,
            ),
            p["version"],
        )
    ids = [p["id"] for p in people]
    until = stamp(end - timedelta(minutes=10))
    if profile is not None:
        profile.update(people=ids, links=links, until=until)
    return ids, until


def draft(trial, people, until):
    name = trial["route"]
    methods = ["compare", "synthesis"]
    policy = dict(
        mode="auto",
        objective="balanced",
        max_micro_usd=40000,
        max_calls=8,
        until=until,
        retries=int(name == "fault"),
        allow_backup=False,
        pool=people,
        columns=[],
    )
    if name == "research":
        text, objectives = trial["data"], trial["objectives"]
        policy.update(study=trial["study"])
        methods[0] = "study"
    elif name == "engineering":
        text, objectives = trial["case"]["source"], trial["objectives"]
        policy.update(engineering=trial["engineering"])
        methods = ["patch", "inspect"]
    else:
        text = trial["sample"]["csv"]
        objective = goal(trial["sample"])
        objectives = [objective, "依据上游成果写明结果和限制。" + objective]
        policy.update(columns=trial["sample"]["columns"])
        if name == "delegation":
            policy.update(delegate=True)
        if name == "fallback":
            policy.update(pool=people[:1], mode="solo")
    data = dict(
        goal=objectives[0],
        space_id=None,
        space_name="独立核对",
        project_name="公开试验",
        receiver="manual",
        identity_id=None,
        reference=None,
        valid_until=None,
        clarification="",
        material=dict(name="sample.csv", text=text, sha256=fingerprint(text)),
        orchestration=policy,
        limit=5 if name == "delegation" else 4,
        criteria=[],
        tasks=[],
    )
    for i, m in enumerate(methods):
        k = "C" + str(i + 1)
        data["criteria"].append(dict(key=k, text=crew_tools.METHODS[m]))
        data["tasks"].append(
            dict(
                key="AB"[i],
                objective=objectives[i],
                method=m,
                covers=[k],
                depends_on=[] if not i else ["A"],
                assignee_id=None if name == "fallback" else people[i],
            )
        )
    return data


def run_case(env, path, trial, profile=None):
    user = Client(env["CLOSURE_ORIGIN"])
    try:
        user.pair(
            subprocess.check_output(
                [sys.executable, "-m", "closure", "issue"], env=env, text=True
            ).strip()
        )
        people, until = setup(user, trial, profile)
        body = draft(trial, people, until)
        intake = user.command("intake.open", dict(draft=body, source=None))["resource"]["id"]

        def lookup():
            return user.get("intakes/" + intake)

        info = lookup()
        submit = dict(intake_id=intake, draft=body, prior_id=None, prior_digest=None)
        if trial["route"] == "fallback":
            try:
                user.command("proposal.submit", submit, info["version"], preview=True)
            except httpx.HTTPStatusError as error:
                check(400 <= error.response.status_code < 500, "Unexpected denial")
                write(path / "denied.json", error.response.json())
            else:
                raise RuntimeError("Unapproved fallback admitted")
            check(
                not user.resources("projects") and len(user.resources("turns")) == 2,
                "Unauthorized effect",
            )
            body["orchestration"]["allow_backup"] = True
        user.command("proposal.submit", submit, info["version"])
        detail = lookup()
        item = detail["review"]
        write(path / "review.json", item)
        check(item["draft"] == body and item["execution_digest"], "Review drift")
        if trial["route"] == "fallback":
            check(all(q["route"] == "backup" for q in item["work"]["assignments"]), "Non-backup plan")
        args = dict(
            proposal_id=item["id"],
            intake_id=intake,
            intake_version=detail["version"],
            execution_digest=item["execution_digest"],
            **{k: item["data"][k] for k in ("digest", "baseline", "graph_revision")},
        )
        if changes := item.get("budget_changes"):
            # Additional local work units, never a change to either API cap.
            check(
                profile is not None
                and len(changes) == 1
                and changes[0]["scope"] == "global"
                and 0 < changes[0]["old_limit"] < changes[0]["new_limit"] <= 24
                and changes[0]["new_limit"] - changes[0]["old_limit"] <= body["limit"],
                "Unapproved local work adjustment",
            )
            args["budget_changes"] = changes
        started = time.monotonic()
        key = uid()

        def submit_once():
            return user.command("proposal.approve_apply", args, item["version"], key=key)

        check(submit_once() == submit_once(), "Non-idempotent approval")
        delivery = wait_for(
            lambda: lookup()["delivery"], lambda d: d["state"] not in ("executing", "waiting"), 220
        )
        elapsed = round(1000 * (time.monotonic() - started))
        write(path / "delivery.json", delivery)
        check(delivery["state"] == "submitted" and not delivery["gaps"], "Delivery not ready")
        check(all(t["current"] and t["receipt"] for t in delivery["tasks"]), "Incomplete checks")
        outputs = [crew_tools.unpack(t["output"]) for t in delivery["tasks"]]
        if "study" in trial:
            check(
                outputs[0]["evidence"]["rows"] == trial["reference"],
                "Independent research reference mismatch",
            )
        elif "case" in trial:
            check(code_case.passed(outputs[0]["evidence"]["tests"]), "Regression mismatch")
        else:
            rows = [
                [r["group"], str(r["n"]), str(r["missing"]), r["delta"], r["unit"]]
                for r in outputs[0]["evidence"]["rows"]
            ]
            check(
                rows == trial["sample"]["reference"] and outputs[1]["value"] == rows[0][3], "Wrong result"
            )
        user.command(
            "delivery.decide",
            dict(
                application_id=delivery["application_id"],
                action="accept",
                task_id=None,
                comment="",
                digest=delivery["digest"],
            ),
            delivery["version"],
        )
        final = lookup()["delivery"]
        [application] = [
            record for record in user.resources("applications") if record["id"] == final["application_id"]
        ]
        [mission] = [
            record
            for record in user.resources("missions")
            if record["id"] == application["data"]["mission_id"]
        ]
        check(final["state"] == "accepted" and mission["data"]["complete"], "No signoff")
        write(
            path / "owner.json",
            dict(
                application=final["application_id"],
                execution_ms=elapsed,
                state=final["state"],
                billing=user.get("models")["connections"],
            ),
        )
    except httpx.HTTPStatusError as error:
        write(path / "error.json", error.response.json())
        raise
    finally:
        user.close()
