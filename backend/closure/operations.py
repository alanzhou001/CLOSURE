"""Local owner diagnostics and the send-disabled Asia/Shanghai morning draft."""

from datetime import timedelta
from shutil import disk_usage
from zoneinfo import ZoneInfo
from .core import parse, stamp, require
from . import policy, delivery

ZONE = ZoneInfo("Asia/Shanghai")
SOURCES = (
    "weather",
    "health",
    "mail",
    "mail_client",
    "calendar",
    "lms",
    "projects",
    "risks",
    "papers",
    "news",
)
UNAVAILABLE = {
    "denied": "未授权，未读取",
    "failed": "同步失败，无法确认新增",
    "expired": "数据已过期或覆盖不足",
    "invalid": "来源或授权证据不足",
    "empty": "已核查，无新增",
}


def evaluate(name, now, item, origin):
    row = dict(
        source=name,
        origin=origin,
        scope=[],
        source_at=None,
        collected_at=None,
        coverage=None,
        reference=None,
        zone=None,
        location=None,
    )

    def missing(reason):
        return row | dict(state=reason, text=UNAVAILABLE[reason])

    if not item or not item.get("scope"):
        return missing("denied")
    for key in ("scope", "source_at", "collected_at", "coverage", "reference", "zone", "location"):
        row[key] = item.get(key)
    if not isinstance(row["scope"], list):
        return missing("invalid")
    if item.get("failed"):
        return missing("failed")
    try:
        start, end = map(parse, row["coverage"])
        collected = parse(row["collected_at"])
        updated = parse(row["source_at"])
        if not row["reference"] or not row["zone"] or not updated <= collected <= now:
            return missing("invalid")
        ZoneInfo(row["zone"])
        if not start <= now < end or now - collected > timedelta(hours=24):
            return missing("expired")
        if name == "weather" and (not row["location"] or now - updated > timedelta(hours=24)):
            return missing("invalid")
        if name == "health":
            row["authorized_range"] = item["authorized_range"]
            left, right = map(parse, item["authorized_range"])
            if not left <= start < end <= right:
                return missing("invalid")
        fields = item["fields"]
        if not isinstance(fields, dict) or not set(fields) <= set(row["scope"]):
            return missing("invalid")
        if not fields:
            return missing("empty")
        return row | dict(
            state="available", text="待核实" if name in ("news", "papers") else "已核查", fields=fields
        )
    except (TypeError, ValueError, KeyError, AttributeError, OverflowError):
        return missing("invalid")


def build(now, inputs, *, controlled=True):
    rows = [
        evaluate(
            name,
            now,
            inputs.get(name),
            "fixture" if controlled else ("local" if name in inputs else "unconnected"),
        )
        for name in SOURCES
    ]
    return dict(
        day=now.astimezone(ZONE).date().isoformat(),
        created_at=stamp(now),
        sources=rows,
        mode="shadow",
        send_enabled=False,
    )


def daily(tx):
    require(tx.actor["role"] == "K", "SCOPE_DENIED")
    if (
        tx.system["data"]["phase"] != "M3"
        or tx.system["data"]["paused"]
        or tx.system["meta"].get("recovery_id")
    ):
        return
    now = tx.now
    local = now.astimezone(ZONE)
    day = local.date().isoformat()
    if local.hour < 10 or tx.find("_briefs", day):
        return
    from .decision import _deadline

    end = now + timedelta(days=7)
    tasks = [
        r
        for r in tx.all("tasks")
        if tx.scope_active(tx.project(r)) and r["id"] in tx.get("graphs", tx.project(r))["data"]["nodes"]
    ]
    deadlines = [
        dict(task=t["id"], deadline=stamp(at))
        for t in tasks
        if t["data"]["state"] not in ("succeeded", "cancelled")
        and (at := _deadline(tx, t))
        and now <= at <= end
    ]

    def source(fields, until):
        return dict(
            scope=list(fields),
            reference="local:cursor:" + str(tx.seq),
            zone="Asia/Shanghai",
            source_at=stamp(now),
            collected_at=stamp(now),
            coverage=[stamp(now), stamp(until)],
            fields=fields,
        )

    draft = build(
        now,
        dict(
            projects=source(
                dict(
                    projects=len(tx.all("projects")),
                    accepted=sum(
                        t["data"]["state"] == "succeeded" and not t["data"]["stale"] for t in tasks
                    ),
                    blocked=sum(t["data"]["state"] == "blocked" for t in tasks),
                ),
                now + timedelta(days=1),
            ),
            risks=source(dict(reminders=deadlines), end),
        ),
        controlled=False,
    )
    tx.add("_briefs", draft, id=day)
    tx.touch(tx.system)


def latest(tx):
    rows = tx.all("_briefs")
    return rows[-1]["data"] if rows else None


def ready_worker_count(tx):
    """Count usable bindings independently of the global scheduling pause."""
    return sum(
        1
        for w in tx.all("workers")
        if w["data"]["enabled"] and w["meta"].get("bound") and parse(w["data"]["expires_at"]) > tx.now
    )


def alerts(tx, free):
    if tx.system["data"]["phase"] != "M3":
        return []
    draft = latest(tx)
    days = draft["day"] if draft else "pending"
    out = ["M3|policy|" + tx.system["meta"].get("routing", "v1"), "M3|draft|" + days, "M3|send|disabled"]
    if tx.system["meta"].get("recovery_id"):
        out.append("M3|recovery|hold")
    if free < 1024**3:
        out.append("disk capacity low")
    if draft:
        out.extend("M3|" + s["source"] + "|" + s["state"] for s in draft["sources"])
    return out


def admin(tx, p):
    from .recovery import _owner

    _owner(tx)
    require(tx.system["data"]["phase"] == "M3", "FEATURE_DISABLED")
    action = p["action"]
    if action == "policy":
        return policy.switch(tx, p["version"])
    if action == "replay":
        return policy.replay(list(policy.history(tx)), p["version"])
    if action == "outbox-retry":
        return delivery.retry(tx, p["event"])
    if action == "brief":
        return latest(tx) or dict(state="pending", send_enabled=False)
    from .simulator import Receiver

    deliveries = len(Receiver(tx.settings.receiver).records(None))
    return dict(
        metrics=dict(
            receiver_count=deliveries,
            cursor=tx.seq,
            paused=tx.system["data"]["paused"],
            send_disabled=True,
            occurrences=len(tx.all("occurrences")),
            drafts=len(tx.all("_briefs")),
            unknown=sum(r["data"]["status"]["state"] == "unknown" for r in tx.all("effects")),
            workers=len(tx.all("workers")),
            ready_workers=ready_worker_count(tx),
        ),
        policy=tx.system["meta"].get("routing", "v1"),
        alerts=alerts(tx, disk_usage(tx.files).free),
        failed=[
            r[0]
            for r in tx.c.exec_driver_sql("SELECT event_id FROM outbox WHERE failed AND NOT delivered")
        ],
        schedules=[
            dict(id=r["id"], next_at=r["data"]["next_at"], reason=r["meta"]["reason"])
            for r in tx.all("schedules")
        ],
    )
