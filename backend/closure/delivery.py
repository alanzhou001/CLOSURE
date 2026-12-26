"""Durable notification delivery. Nothing here has effect-dispatch authority."""

from datetime import timedelta


def consume(tx, event, consumer="projection", apply=None):
    inserted = tx.c.exec_driver_sql(
        "INSERT INTO consumer_receipts VALUES (%s,%s) ON CONFLICT DO NOTHING RETURNING event_id",
        (consumer, event["event_id"]),
    ).first()
    if inserted and apply:
        apply(tx, event)
    return bool(inserted)


def flush(tx, apply=None, limit=200):
    sql = tx.c.exec_driver_sql
    rows = sql(
        """SELECT event_id,attempts,payload FROM outbox JOIN events USING(event_id)
             WHERE NOT delivered AND NOT failed AND available_at<=%s ORDER BY seq LIMIT %s FOR UPDATE OF outbox""",
        (tx.now, limit),
    ).all()
    for id, attempts, event in rows:
        try:
            with tx.c.begin_nested():
                consume(tx, event, apply=apply)
        except (OSError, TimeoutError):
            sql(
                """UPDATE outbox SET attempts=attempts+1,available_at=%s,failed=%s,
                last_error='DELIVERY_UNAVAILABLE' WHERE event_id=%s""",
                (tx.now + timedelta(seconds=2**attempts), attempts >= 4, id),
            )
        else:
            sql(
                "UPDATE outbox SET attempts=attempts+1,delivered=true,last_error=NULL WHERE event_id=%s",
                (id,),
            )
    return len(rows)


def trim(tx, window=5000):
    """Advance only the notification replay floor. Never erase audit data."""
    if window < 1:
        raise ValueError("Window must be positive")
    tx.c.exec_driver_sql("UPDATE control SET floor=greatest(floor,%s) WHERE id=1", (tx.seq - window,))
