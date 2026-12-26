"""One PostgreSQL transaction for authoritative rows and relational invariants."""

from psycopg.types.json import Jsonb

from .contract import check
from .core import SINGULAR, public, ref, stamp, uid

EVENT_NAMES = {
    "graphs": "graph.revised",
    "agent_specs": "agent.changed",
    "knowledge": "knowledge.changed",
    "knowledge_versions": "knowledge.changed",
    "messages": "message.sent",
    "artifacts": "artifact.created",
    "decisions": "decision.recorded",
    "delegations": "delegation.created",
    "reconciliations": "run.reconciled",
    "snapshots": "snapshot.invalidated",
    "blackboard": "project.changed",
    "templates": "system.changed",
    "outbox": "system.changed",
    "health": "system.changed",
}


def relations(c, r):
    sql = c.exec_driver_sql
    k, i, d, m = r["kind"], r["id"], r["data"], r["meta"]
    if k == "missions":
        sql("INSERT INTO missions VALUES (%s,%s) ON CONFLICT DO NOTHING", (i, d["first_project_id"]))
    elif k == "projects":
        sql("INSERT INTO projects VALUES (%s,%s) ON CONFLICT DO NOTHING", (i, d["mission_id"]))
    elif k == "tasks":
        sql("INSERT INTO tasks VALUES (%s,%s) ON CONFLICT DO NOTHING", (i, d["project_id"]))
    elif k == "graphs":
        p, rev = d["project_id"], d["revision"]
        if d["nodes"]:
            sql(
                "INSERT INTO graph_nodes VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                [(p, rev, x) for x in d["nodes"]],
            )
        if d["edges"]:
            sql(
                "INSERT INTO graph_edges VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                [(p, rev, e["from_task_id"], e["to_task_id"]) for e in d["edges"]],
            )
    elif k == "runs":
        sql(
            "INSERT INTO runs VALUES (%s,%s,%s,%s,%s) ON CONFLICT(id) DO UPDATE SET state=EXCLUDED.state",
            (i, d["task_id"], d["attempt"], d["state"], d["recovery_point_id"]),
        )
    elif k == "reviews":
        sql(
            "INSERT INTO reviews VALUES (%s,%s,%s,%s) ON CONFLICT(id) DO UPDATE SET status=EXCLUDED.status",
            (
                i,
                m.get("job_id") or d["request"]["target_run_id"],
                d["request"]["reviewer_id"],
                d["status"],
            ),
        )
    elif k == "knowledge_versions":
        sql(
            "INSERT INTO knowledge_versions VALUES (%s,%s,%s) ON CONFLICT(id) DO NOTHING",
            (i, d["item_id"], d["revision"]),
        )
    elif k == "artifacts":
        sql("INSERT INTO artifacts VALUES (%s) ON CONFLICT DO NOTHING", (i,))
    elif k == "snapshots":
        if (
            sql("INSERT INTO snapshots VALUES (%s) ON CONFLICT DO NOTHING RETURNING id", (i,)).first()
            and d["refs"]
        ):
            sql(
                "INSERT INTO snapshot_refs VALUES (%s,%s,%s)",
                [
                    (
                        i,
                        r["id"] if r["kind"] == "knowledge_version" else None,
                        r["id"] if r["kind"] == "artifact" else None,
                    )
                    for r in d["refs"]
                ],
            )
    elif k == "_attempts":
        sql(
            "INSERT INTO effect_attempts VALUES (%s,%s,%s,%s) ON CONFLICT(id) DO UPDATE SET state=EXCLUDED.state",
            (i, d["intent_id"], d["approval_id"], d["state"]),
        )
    elif k == "reservations" and d["details"]:
        sql(
            "INSERT INTO reservation_details VALUES (%s,%s) ON CONFLICT DO NOTHING",
            [(i, x["charge_id"]) for x in d["details"]],
        )


def persist(tx):
    sql = tx.c.exec_driver_sql
    # Retire old unique owners before opening a successor.
    for key, r in sorted(tx._dirty.items(), key=lambda pair: pair[0] in tx._new):
        k, i = key
        if k in SINGULAR and not k.startswith("_"):
            check("Resource", public(r))
        args = (k, i, r["version"], Jsonb(r["data"]), Jsonb(r["meta"]), r["created_at"])
        stmt = "INSERT INTO resources VALUES (%s,%s,%s,%s,%s,%s)"
        if key not in tx._new:
            stmt += " ON CONFLICT(kind,id) DO UPDATE SET data=EXCLUDED.data,meta=EXCLUDED.meta,version=EXCLUDED.version"
        sql(stmt, args)
        relations(tx.c, r)
    tx.hook("before_guard")
    tx.now = tx.live_now()
    for guard in tx._guards:
        guard()
    explicit = {(row["kind"], row["id"]) for _, row, _, _ in tx._events}
    for row in tx.changed:
        k = row["kind"]
        if (k, row["id"]) in explicit:
            continue
        if k == "snapshots" and not row["data"]["stale"]:
            continue
        tx.event(EVENT_NAMES.get(k, SINGULAR[k] + ".changed"), row)
    actor = {"K": "kernel", "O": "owner", "V": "verifier", "R": "agent", "W": "worker", "E": "verifier"}[
        tx.actor["role"]
    ]
    for typ, row, reason, refs in tx._events:
        tx.seq += 1
        event = dict(
            event_id=uid(),
            seq=tx.seq,
            schema_version=2,
            type=typ,
            ts=stamp(tx.now),
            actor=dict(kind=actor, id=tx.actor["id"], version=1),
            subject=ref(row),
            scope_id=tx.project(row),
            trace_id=tx.trace_id,
            causation_id=None,
            payload=dict(
                version=row["version"],
                state=(
                    "revoked"
                    if (row["kind"] == "grants" and row["data"]["revoked_at"])
                    or (row["kind"] == "workers" and not row["data"]["enabled"])
                    else None
                )
                or row["data"].get("state")
                or (
                    row["data"].get("status", {}).get("state")
                    if row["kind"] == "effects"
                    else row["data"].get("status")
                ),
                reason=reason,
                refs=refs,
            ),
        )
        check("Event", event)
        sql("INSERT INTO events VALUES (%s,%s,%s)", (tx.seq, event["event_id"], Jsonb(event)))
        sql("INSERT INTO outbox(event_id) VALUES (%s)", (event["event_id"],))
    if tx._events:
        sql("UPDATE control SET seq=%s WHERE id=1", (tx.seq,))
