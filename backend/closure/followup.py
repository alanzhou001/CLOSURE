"""Rule-based portfolio scan. The tick path can never enqueue a model call."""

from collections import defaultdict
from datetime import timedelta

from . import decision, dialogue, goals, intakes
from .core import digest, ref, require, stamp
from .crew_tools import compact

LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def _features(tx, rows):
    scopes = []
    for pid in sorted({tx.project(t) for t in rows}):
        tasks = [t for t in rows if tx.project(t) == pid]
        dates = [v for t in tasks if (v := decision._deadline(tx, t))]
        mandate = tx.find("mandates", pid)
        d = mandate["data"] if mandate else {}
        scopes.append(
            dict(
                project_id=pid,
                until=stamp(min(dates)) if dates else None,
                weight=d.get("weight", 1),
                pending=len(tasks),
                held=d.get("hold", False),
            )
        )
    return scopes


def _condition(tx, family, rows, identity=None, channel=None):
    scopes = _features(tx, rows)
    task_ids = sorted(t["id"] for t in rows)
    projects = [s["project_id"] for s in scopes]
    guards = []
    for pid in projects:
        mandate = tx.find("mandates", pid)
        guards.append(
            [ref(tx.get("projects", pid)), ref(tx.get("graphs", pid)), ref(mandate) if mandate else None]
        )
    for t in sorted(rows, key=lambda v: v["id"]):
        a = t["meta"].get("assignment")
        guards.append([ref(t), ref(tx.get("participations", a["seat_id"])) if a else None])
    # The stable identity deduplicates recurring scans; the changing basis
    # fences an obsolete decision about an older graph, role or queue.
    group = digest([family, identity, channel, projects])
    data = dict(
        family=family,
        identity_id=identity,
        task_ids=task_ids,
        subjects=scopes,
        basis=digest([group, scopes, guards]),
    )
    return group, data


def _conditions(tx):
    by_person = defaultdict(list)
    by_link = defaultdict(list)
    by_tool = defaultdict(list)
    late = defaultdict(list)
    blocked = defaultdict(list)
    duplicate = defaultdict(list)
    verifying = []
    active = []
    for task in tx.all("tasks"):
        d = task["data"]
        pid = d["project_id"]
        if d["stale"] or d["state"] in goals.TERMINAL or not tx.scope_active(pid):
            continue
        if task["id"] not in tx.get("graphs", pid)["data"]["nodes"]:
            continue
        a = task["meta"].get("assignment")
        allowed = not a or tx.participating(a["seat_id"])
        if d["state"] == "blocked" or not allowed:
            blocked[pid].append(task)
        deadline = decision._deadline(tx, task)
        if deadline and deadline <= tx.now + timedelta(minutes=10):
            late[pid].append(task)
        if d["state"] == "verifying":
            if a:
                verifying.append(task)
            continue
        if not a or not allowed or d["state"] not in ("ready", "running", "queued"):
            continue
        active.append(task)
        by_person[a["identity_id"]].append(task)
        by_link[a["plan"]["connection_id"]].append(task)
        by_tool[a["plan"]["tool"]].append(task)
        sources = [
            tx.get(knowledge_kind(r), r["id"])["data"].get("sha256")
            for r in d["required_inputs"]
            if r["kind"] in ("artifact", "knowledge_version")
        ]
        if sources:
            duplicate[digest([sources, a["plan"]["method"], d["objective"]])].append(task)

    def projects(rows):
        return tuple(sorted({tx.project(t) for t in rows}))

    claimed = set()
    # Shared connection, context and expert often describe the SAME wait.
    for kind, groups in (("identity", by_person), ("connection", by_link), ("tool", by_tool)):
        for label, rows in sorted(groups.items()):
            group = projects(rows)
            n = tx.settings.tool_slots.get(label, tx.settings.global_slots) if kind == "tool" else 1
            if len(group) < 2 or len(rows) <= n or group in claimed:
                continue
            claimed.add(group)
            yield _condition(
                tx, "conflict", rows, label if kind == "identity" else None, kind + "/" + label
            )
    from .orchestration import capacities

    if (
        len(projects(active)) >= 2
        and projects(active) not in claimed
        and len(active) > min(tx.settings.global_slots, capacities(tx.settings)["context"])
    ):
        claimed.add(projects(active))
        yield _condition(tx, "conflict", active, channel="capacity")
    if len(projects(verifying)) >= 2 and len(verifying) > tx.settings.verification_slots:
        yield _condition(tx, "verification", verifying)
    for label, rows in duplicate.items():
        if len(projects(rows)) >= 2 and projects(rows) not in claimed:
            yield _condition(tx, "duplicate", rows, channel=label)
    for family, items in (("deadline", late), ("blocked", blocked)):
        for rows in items.values():
            yield _condition(tx, family, rows)


def knowledge_kind(r):
    return "artifacts" if r["kind"] == "artifact" else "knowledge_versions"


def scan(tx):
    """Run only from a service cycle. No prompts and no paid calls here."""
    require(tx.settings.m4 and tx.actor["role"] == "K", "SCOPE_DENIED")
    known = {r["meta"]["group"]: r for r in tx.all("signals") if not r["meta"].get("closed")}
    for group, fields in _conditions(tx):
        existing = known.pop(group, None)
        if existing:
            if existing["data"]["basis"] == fields["basis"]:
                continue
            if existing["data"]["state"] == "applied" and not any(s["held"] for s in fields["subjects"]):
                # Keep the signed receipt, do not nag for the same workload.
                if set(fields["task_ids"]) <= set(existing["meta"]["cohort"]):
                    continue
            tx.private(existing)["meta"]["closed"] = True
            if existing["data"]["state"] in ("open", "kept"):
                tx.touch(existing)["data"]["state"] = "resolved"
        cohort = set(fields["task_ids"])
        for pid in [s["project_id"] for s in fields["subjects"]]:
            cohort.update(tx.get("graphs", pid)["data"]["nodes"])
        tx.add(
            "signals",
            dict(
                **fields,
                state="open",
                at=stamp(tx.now),
                watermark=tx.seq,
                suggested_id=None,
                selected_id=None,
                turn_id=None,
                decision_at=None,
            ),
            dict(group=group, cohort=sorted(cohort)),
        )
    for row in known.values():
        tx.private(row)["meta"]["closed"] = True
        if row["data"]["state"] in ("open", "kept"):
            tx.touch(row)["data"]["state"] = "resolved"


def _current(tx, row):
    d = row["data"]
    require(not row["meta"].get("closed") and d["state"] in ("open", "kept"), "STALE_VERSION")
    require(
        any(
            group == row["meta"]["group"] and d["basis"] == fields["basis"]
            for group, fields in _conditions(tx)
        ),
        "STALE_VERSION",
        "冲突或授权已经变化，请刷新。",
    )
    return d


def _messages(tx, row):
    d = _current(tx, row)
    require(
        d["family"] in ("conflict", "verification") and 2 <= len(d["subjects"]) <= len(LETTERS),
        "SCOPE_DENIED",
    )
    summary = []
    for letter, s in zip(LETTERS, d["subjects"]):
        mandate = tx.find("mandates", s["project_id"])
        require(
            mandate and mandate["data"]["summary"], "SCOPE_DENIED", "涉及项目须分别允许最小协调摘要。"
        )
        stages = set()
        channels = set()
        for tid in d["task_ids"]:
            task = tx.get("tasks", tid)
            if tx.project(task) != s["project_id"]:
                continue
            # Only closed enums. No names, ids, free text, bodies, amounts
            # spent by other projects, or user-controlled prompt fragments.
            app = tx.get("applications", task["meta"]["work_id"])
            intake = tx.get("intakes", app["data"]["intake_id"])
            channels.add(intake["meta"]["draft"]["receiver"])
            stages.add(task["meta"]["assignment"]["plan"]["method"])
        summary.append(
            dict(
                option=letter,
                until=s["until"],
                weight=s["weight"],
                pending=s["pending"],
                stages=sorted(stages),
                intake=sorted(channels),
            )
        )
    return [
        dict(
            role="system",
            content="Recommend which option gets the shared seat first. Weigh deadlines, "
            "priority weight and remaining work. Return just one option letter. No punctuation.",
        ),
        dict(role="user", content=compact(dict(resource=d["family"], options=summary))),
    ]


def reconstruct(tx, turn):
    m, d = turn["meta"], turn["data"]
    row = tx.get("signals", d["signal_id"])
    person = tx.get("identities", m["identity_id"])
    require(
        row["data"]["turn_id"] == turn["id"]
        and row["data"]["state"] == "open"
        and person["version"] == m["identity_version"]
        and person["data"]["coordinator"]
        and d["connection_id"] in (person["data"]["primary_id"], person["data"]["backup_id"]),
        "SCOPE_DENIED",
    )
    return _messages(tx, row)


def accept(tx, turn, answer):
    row = tx.get("signals", turn["data"]["signal_id"])
    label = answer.strip().upper()
    options = row["data"]["subjects"]
    require(len(label) == 1 and label in LETTERS[: len(options)], "INVALID_INPUT")
    tx.touch(row)["data"]["suggested_id"] = options[LETTERS.index(label)]["project_id"]


def _consult(tx, row, p):
    intakes.access(tx)
    d = row["data"]
    require(d["state"] == "open" and not d["turn_id"], "INVALID_TRANSITION")
    person = tx.get("identities", p["identity_id"])
    require(
        person["data"]["coordinator"]
        and p["connection_id"] in (person["data"]["primary_id"], person["data"]["backup_id"]),
        "SCOPE_DENIED",
    )
    conn = tx.get("connections", p["connection_id"])
    tx.check_version(conn, p["connection_version"])
    require(conn["data"].get("managed"), "SCOPE_DENIED")
    dialogue.allowed(tx, conn, verified=True)
    messages = _messages(tx, row)
    turn = dialogue.enqueue(
        tx,
        conn,
        p["ceiling_micro_usd"],
        messages,
        meta=dict(identity_id=person["id"], identity_version=person["version"]),
        signal=row,
    )
    tx.touch(row)["data"]["turn_id"] = turn["id"]
    return turn


def command(tx, name, p, version):
    row = tx.get("signals", p["signal_id"])
    tx.check_version(row, version)
    d = _current(tx, row)
    if name == "signal.consult":
        return _consult(tx, row, p)
    require(name == "signal.decide")
    if p["action"] == "keep":
        require(not p["first_id"] and d["state"] == "open", "INVALID_TRANSITION")
        tx.touch(row)["data"].update(state="kept", decision_at=stamp(tx.now))
        row["meta"]["kept_at"] = stamp(tx.now)
        return row
    first = p["first_id"]
    require(
        d["family"] in ("conflict", "verification") and first in [s["project_id"] for s in d["subjects"]],
        "SCOPE_DENIED",
    )
    # Release only these projects, once. The priority is tied to the task ids
    # in this decision. No grant, cost, dependency, role or deadline changes.
    for subject in d["subjects"]:
        pid = subject["project_id"]
        mandate = tx.find("mandates", pid)
        if not mandate:
            mandate = tx.add(
                "mandates",
                dict(
                    project_id=pid,
                    lead_id=None,
                    weight=1,
                    hold=False,
                    summary=False,
                    history=[],
                    priority_at=None,
                ),
                id=pid,
            )
        tx.touch(mandate)["data"].update(hold=False, priority_at=stamp(tx.now) if pid == first else None)
        mandate["meta"]["preferred"] = [
            i for i in d["task_ids"] if pid == first and tx.project(tx.get("tasks", i)) == pid
        ]
    tx.touch(row)["data"].update(state="applied", selected_id=first, decision_at=stamp(tx.now))
    return row
