"""Consistent read models. Page cursors reference a private expiring snapshot."""

from datetime import timedelta
from shutil import disk_usage

from psycopg.types.json import Jsonb

from .stages import alerts as stage_alerts
from .core import GLOBAL, SINGULAR, SYSTEM, digest, fail, public, ref, require, stamp, uid


def diagnostics(tx):
    from .operations import alerts, ready_worker_count

    pending, failed, oldest, error = tx.c.exec_driver_sql("""
        SELECT count(*) FILTER(WHERE NOT failed), count(*) FILTER(WHERE failed),
           min((payload->>'ts')::timestamptz), max(last_error)
        FROM outbox JOIN events USING(event_id) WHERE NOT delivered""").one()
    count = ready_worker_count(tx)
    free = disk_usage(tx.files).free
    lag = max(0, int((tx.now - oldest).total_seconds())) if oldest else 0
    for kind, d in [
        (
            "outbox",
            dict(
                pending=pending,
                failed=failed,
                oldest_at=stamp(oldest) if oldest else None,
                last_error=error,
            ),
        ),
        (
            "health",
            dict(
                db_ready=True,
                worker_count=count,
                disk_free_bytes=free,
                outbox_lag_seconds=lag,
                alerts=(["outbox delivery failed"] if failed else [])
                + ([] if count else ["no active workers"])
                + stage_alerts(tx)
                + alerts(tx, free),
            ),
        ),
    ]:
        yield dict(kind=kind, id=SYSTEM, version=max(1, tx.seq), data=d, created_at="", meta={})


M4_KINDS = {
    "mandates",
    "facets",
    "disclosures",
    "retrievals",
    "recipes",
    "licenses",
    "invocations",
    "signals",

    "intakes",
    "proposals",
    "applications",
    "model_accounts",
    "identities",
    "participations",
    "connections",
    "turns",
    "conversations",
}


def projection(tx, row):
    view = public(row)
    if row["kind"] == "system" and tx.settings.m4:
        view["data"] = dict(view["data"], m4=True)
    if row["kind"] == "missions":
        from . import goals

        view["data"] = goals.read_progress(tx, row)
    if row["kind"] == "knowledge_versions":
        item = tx.get("knowledge", row["data"]["item_id"])
        if item["data"]["visibility"] in ("agent_private", "session"):
            view["data"] = dict(view["data"], body=None)
    return view


def rows(tx, kind, q):
    require(
        tx.system["data"]["phase"] == "M3" or kind not in ("schedules", "occurrences"), "FEATURE_DISABLED"
    )
    require(tx.settings.m4 or kind not in M4_KINDS, "FEATURE_DISABLED")
    pid, space = q.get("project_id"), q.get("space_id")
    mission = tx.get("projects", pid)["data"]["mission_id"] if pid else None
    if space:
        tx.get("spaces", space)
    choices = (
        [kind]
        if kind
        else [
            k
            for k in SINGULAR
            if not k.startswith("_")
            and (tx.settings.m4 or k not in M4_KINDS)
            and (tx.system["data"]["phase"] == "M3" or k not in ("schedules", "occurrences"))
        ]
    )
    items = []
    for k in choices:
        if k in ("outbox", "health"):
            items.extend(
                r for r in diagnostics(tx) if r["kind"] == k and not (pid or space or q.get("state"))
            )
            continue
        for r in tx.all(k):
            d = r["data"]
            if pid or space:
                project = tx.project(r)
                mid = (
                    r["id"]
                    if k == "missions"
                    else (tx.get("projects", project)["data"]["mission_id"] if project else None)
                )
                sid = (
                    r["id"]
                    if k == "spaces"
                    else tx.get("missions", mid)["data"]["space_id"]
                    if mid
                    else None
                )
                if space and sid != space:
                    continue
                if pid and project != pid and not (k == "missions" and mid == mission):
                    continue
            state = d.get("state", d.get("status"))
            if isinstance(state, dict):
                state = state.get("state")
            if q.get("state") and state != q["state"]:
                continue
            items.append(r)
    items.sort(
        key=lambda r: (r["created_at"], r["id"], r["kind"]), reverse=q.get("order") == "created_desc"
    )
    return [projection(tx, r) for r in items]


def inbox(tx, run):
    require("message.read" in tx.actions(run), "SCOPE_DENIED")
    pid = tx.project(run)
    from . import coordination

    sub = coordination.subscription(tx, run) if run["meta"].get("mode") == "managed" else None
    result = []
    for m in sorted(tx.all("messages"), key=lambda x: x["meta"]["commit_seq"]):
        d = m["data"]
        if (sub and not coordination.visible(sub, m)) or (not sub and m["meta"].get("work_id")):
            continue
        if d["project_id"] != pid or d["recipient_id"] not in (None, run["data"]["agent_id"]):
            continue
        output = dict(d)
        output["refs"] = [
            r
            for r in d["refs"]
            if r["kind"] not in ("artifact", "knowledge_version")
            or (
                ("artifact.read" if r["kind"] == "artifact" else "knowledge.read") in tx.actions(run)
                and r in tx.get("snapshots", run["data"]["snapshot_id"])["data"]["refs"]
            )
        ]
        result.append(dict(id=m["id"], version=m["version"], data=output))
    return result


def page(tx, q, run=None):
    snapshot = "kind" not in q and not run
    limit = q.get("limit", 50)
    owner = tx.session_id if run is None else "run:" + run["id"]
    epoch = tx.system["meta"]["auth_epoch"]
    query = digest({k: v for k, v in q.items() if k not in ("cursor", "view_id")})
    if run and run["meta"].get("mode") == "managed":
        from .coordination import subscription

        query = digest([query, subscription(tx, run)])
    sql = tx.c.exec_driver_sql
    sql("DELETE FROM views WHERE expires_at<=%s OR epoch<>%s", (tx.now, epoch))
    if "cursor" in q or "view_id" in q:
        id, _, pos = q.get("cursor", "").partition(".")
        require(
            pos.isascii() and pos.isdigit() and (not snapshot or q.get("view_id") == id), "CURSOR_EXPIRED"
        )
        frozen = sql(
            "SELECT as_of,resources FROM views WHERE id=%s AND session_id=%s AND query_hash=%s AND epoch=%s",
            (id, owner, query, epoch),
        ).first()
        require(frozen and 0 < int(pos) < len(frozen[1]) and int(pos) % limit == 0, "CURSOR_EXPIRED")
        seq, items = frozen
        offset = int(pos)
    else:
        id, seq, offset = uid(), tx.seq, 0
        items = inbox(tx, run) if run else rows(tx, q.get("kind"), q)
        expiry = tx.now + timedelta(seconds=tx.settings.view_seconds)
        if len(items) > limit or snapshot:
            sql(
                "INSERT INTO views VALUES (%s,%s,%s,%s,%s,%s,%s)",
                (id, owner, query, epoch, seq, expiry, Jsonb(items)),
            )
    end = offset + limit
    cursor = f"{id}.{end}" if end < len(items) else None
    if snapshot:
        pid = q.get("project_id")
        extra = {}
        if tx.settings.m4 and not pid and not offset and tx.session_id and tx.actor.get("_hash"):
            from .overview import portfolio

            extra["portfolio"]=portfolio(tx)
        return dict(
            **extra,
            view_id=id,
            as_of_cursor=seq,
            scope=dict(kind="project" if pid else "global", id=pid or GLOBAL),
            resources=items[offset:end],
            next_cursor=cursor,
            coverage="partial" if cursor else "complete",
        )
    return dict(items=items[offset:end], next_cursor=cursor)


def get(tx, q):
    k, i = q["kind"], q["id"]
    require(
        tx.system["data"]["phase"] == "M3" or k not in ("schedules", "occurrences"), "FEATURE_DISABLED"
    )
    require(tx.settings.m4 or k not in M4_KINDS, "FEATURE_DISABLED")
    if k in ("health", "outbox"):
        for row in diagnostics(tx):
            if k == row["kind"] and i == row["id"]:
                return public(row)
        fail("NOT_FOUND")
    return projection(tx, tx.get(k, i))


def baseline(tx, run, q):
    team = q["target_kind"] == "team"
    require(("team.member" if team else "knowledge.propose") in tx.actions(run), "SCOPE_DENIED")
    target = tx.find("teams" if team else "knowledge", q["id"])
    require(target and tx.project(target) == tx.project(run), "NOT_FOUND")
    result = dict(ref(target), project_id=tx.project(run))
    if not team:
        d = target["data"]
        if d["visibility"] in ("agent_private", "session"):
            require(d["owner_agent_id"] == run["data"]["agent_id"], "NOT_FOUND")
        if d["visibility"] == "session":
            require(tx.session_id and target["meta"].get("session") == tx.session_id, "NOT_FOUND")
        result.update(accepted_revision=d["accepted_revision"])
    return result
