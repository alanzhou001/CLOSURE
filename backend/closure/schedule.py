"""Owner-defined local calendar. Every trigger and graph edit shares the Kernel lock."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from functools import lru_cache
from . import goals, recovery
from .core import require, fail, stamp, parse, uid, digest, DomainError


def activate(tx):
    require(tx.actor["role"] == "K", "SCOPE_DENIED")
    if tx.system["meta"].get("recovery_id"):
        return
    if tx.system["data"]["phase"] != "M3":
        tx.touch(tx.system)["data"]["phase"] = "M3"


def field(raw, lo, hi):
    values = set()
    for chunk in raw.split(","):
        span, slash, step = chunk.partition("/")
        stride = int(step) if slash else 1
        if span == "*":
            a, b = lo, hi
        elif "-" in span:
            left, right = span.split("-")
            a, b = int(left), int(right)
        else:
            a = int(span)
            b = hi if slash else a
        require(lo <= a <= b <= hi and 1 <= stride <= hi - lo + 1)
        values.update(range(a, b + 1, stride))
    return sorted(values)


@lru_cache(maxsize=256)
def compile_rule(cron, zone):
    try:
        m, h, d, mo, w = cron.split(" ")
        return (
            ZoneInfo(zone),
            field(m, 0, 59),
            field(h, 0, 23),
            field(d, 1, 31),
            field(mo, 1, 12),
            {n % 7 for n in field(w, 0, 7)},
            not d.startswith("*") and not w.startswith("*"),
        )
    except (ValueError, ZoneInfoNotFoundError, OverflowError):
        fail("INVALID_INPUT")


def next_at(cron, zone, after, *, previous=False):
    tz, mins, hours, days, months, week, disj = compile_rule(cron, zone)
    local = after.astimezone(tz)
    for offset in range(366 * 9):
        day = local.date() + timedelta(days=-offset if previous else offset)
        dom = day.day in days
        dow = day.isoweekday() % 7 in week
        if day.month not in months or not ((dom or dow) if disj else (dom and dow)):
            continue
        for h in reversed(hours) if previous else hours:
            if not previous and not offset and h < local.hour and not local.fold:
                continue
            for m in reversed(mins) if previous else mins:
                if (
                    not previous
                    and not offset
                    and (h, m) <= (local.hour, local.minute)
                    and not local.fold
                ):
                    continue
                candidate = datetime(day.year, day.month, day.day, h, m, tzinfo=tz, fold=0)
                utc = candidate.astimezone(UTC)
                if (utc <= after if previous else utc > after) and utc.astimezone(tz) == candidate:
                    return utc
    fail("INVALID_INPUT", "日历没有有效日期")


def frozen(tx, p):
    from .decision import _deadline

    pid = p["project_id"]
    t = tx.get("tasks", p["template_task_id"])
    tx.check_version(t, p["template_version"])
    d = t["data"]
    require(d["project_id"] == pid and not t["meta"].get("schedule_id"), "SCOPE_DENIED")
    g = tx.get("graphs", pid)["data"]
    require(
        not any(t["id"] in edge for edge in goals._edges(g))
        and not goals._checks(goals._mappings(g), t["id"])
        and not d["required_tool_ids"]
    )
    require(
        not any(
            e["meta"].get("task_id") == t["id"]
            and e["data"]["status"]["state"] not in ("confirmed", "no_effect", "denied")
            for e in tx.all("effects")
        ),
        "EFFECT_UNKNOWN",
    )
    require(goals._tree_current(tx, t, {}), "SNAPSHOT_STALE")
    limit = _deadline(tx, t)
    require(not limit or limit > tx.now, "DEADLINE_EXPIRED")
    if limit:
        tx.guard(lambda: require(limit > tx.now, "DEADLINE_EXPIRED"))
    spec = {
        key: deepcopy(d[key])
        for key in (
            "objective",
            "criteria",
            "priority",
            "deadline",
            "assigned_agent_id",
            "required_inputs",
            "required_tool_ids",
        )
    }
    spec.update(
        max_attempts=t["meta"]["max_attempts"],
        model_override_id=None,
        supersedes_id=None,
        new_input_confirmed=False,
    )
    return spec


def command(tx, name, p, expected):
    creating = name == "schedule.create"
    r = None if creating else tx.get("schedules", p["schedule_id"])
    if r:
        tx.check_version(r, expected)
    pid = r["data"]["project_id"] if r else p["project_id"]
    require(p.get("project_id", pid) == pid and tx.scope_active(pid), "SCOPE_DENIED")
    recovery.guard_scope(tx, pid)
    change = name == "schedule.state"
    data = (
        dict(r["data"], enabled=p["enabled"])
        if change
        else {k: v for k, v in p.items() if k != "schedule_id"}
    )
    if change:
        require(
            not r["meta"].get("restore_hold")
            and not r["meta"].get("invalid")
            and data["enabled"] != r["data"]["enabled"],
            "INVALID_TRANSITION",
        )
    spec = frozen(tx, data) if not change or data["enabled"] else r["meta"]["spec"]
    due = next_at(data["cron"], data["timezone"], tx.now)
    data["next_at"] = stamp(due) if data["enabled"] else None
    if r:
        tx.add(
            "_schedule_history",
            dict(
                schedule_id=r["id"],
                revision=r["meta"]["revision"],
                rule=deepcopy(r["data"]),
                reason=p.get("reason", name),
                ended=stamp(tx.now),
                spec=r["meta"]["spec"],
            ),
        )
        tx.touch(r)["data"] = data
    else:
        r = tx.add("schedules", data)
    r["meta"].pop("invalid", None)
    r["meta"].pop("restore_hold", None)
    r["meta"].update(spec=spec, revision=r["meta"].get("revision", 0) + 1, reason=p.get("reason", name))
    return r


def _append(tx, r):
    pid = r["data"]["project_id"]
    project = tx.get("projects", pid)
    g = tx.get("graphs", pid)["data"]
    rev = g["revision"] + 1
    nodes = list(g["nodes"])
    for node in nodes.copy():
        t = tx.get("tasks", node)
        if (
            t["meta"].get("schedule_id") == r["id"]
            and t["data"]["state"] in ("succeeded", "cancelled", "failed")
            and not goals._checks(goals._mappings(g), node)
            and not any(node in edge for edge in goals._edges(g))
        ):
            nodes.remove(node)
            continue
        if t["data"]["state"] == "succeeded":
            goals._carry(tx, t, rev)
    ident = uid()
    new = goals._task(tx, pid, r["meta"]["spec"], ident, g["criteria_version"], [])
    new["meta"]["schedule_id"] = r["id"]
    goals._put_graph(
        tx,
        project,
        rev,
        g["criteria_version"],
        nodes + [ident],
        goals._edges(g),
        goals._mappings(g),
        "scheduled task",
    )
    goals.refresh(tx, pid)
    return ident


def _due(tx, r, minute):
    d = r["data"]
    pid = d["project_id"]
    current = parse(d["next_at"])
    if current > minute or not tx.scope_active(pid):
        return 0
    try:
        recovery.guard_scope(tx, pid)
        goals._idle_except(tx, pid, {"id": None})
    except DomainError:
        return 0
    if any(
        tx.project(e) == pid and e["data"]["status"]["state"] in ("dispatching", "unknown")
        for e in tx.all("effects")
    ):
        return 0
    try:
        require(frozen(tx, d) == r["meta"]["spec"], "SNAPSHOT_STALE")
    except DomainError as exc:
        tx.touch(r)["meta"].update(reason=exc.code, stopped_at=d["next_at"], invalid=True)
        d.update(enabled=False, next_at=None)
        return 0
    g = tx.get("graphs", pid)["data"]
    for i in g["nodes"]:
        t = tx.get("tasks", i)
        if t["data"]["stale"] or (t["data"]["state"] == "succeeded" and not goals.current_proof(tx, t)):
            return 0

    def record(first, last, state, task=None):
        tx.add(
            "occurrences",
            dict(
                schedule_id=r["id"],
                scheduled_at=stamp(first),
                covered_until=stamp(last) if last else None,
                task_id=task,
                state=state,
                schedule_revision=r["meta"]["revision"],
            ),
            dict(project_id=pid, reason=state, rule_digest=digest(r["meta"]["spec"])),
        )

    start = current
    if d["misfire_policy"] == "coalesce" and start < minute:
        current = next_at(d["cron"], d["timezone"], minute, previous=True)
    count = 0
    while current <= minute:
        last = current
        current = next_at(d["cron"], d["timezone"], last)
        if d["misfire_policy"] == "skip" and last < minute:
            record(last, None, "skipped")
            count += 1
            if count >= 500:
                break
    tx.touch(r)["data"]["next_at"] = stamp(current)
    if d["misfire_policy"] == "skip" and last < minute:
        return 0
    task = _append(tx, r)
    if start < minute and d["misfire_policy"] == "coalesce":
        record(start, last, "coalesced", task)
    else:
        record(last, None, "queued", task)
    return 1


def fire(tx):
    require(tx.actor["role"] == "K", "SCOPE_DENIED")
    if tx.system["data"]["phase"] != "M3" or tx.system["data"]["paused"]:
        return 0
    minute = tx.now.replace(second=0, microsecond=0)
    return sum(_due(tx, r, minute) for r in tx.all("schedules") if r["data"]["enabled"])
