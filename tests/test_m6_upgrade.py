"""T42/T47. M5 data and authority survive 0009 -> 0010 byte for byte."""

import pytest
from sqlalchemy import event
from sqlalchemy.exc import DBAPIError
from closure.db import migrate
from closure.kernel import Kernel, Settings
from tests.test_api import pair
from tests.test_m4_upgrade import empty
from tests.test_m4_contract_upgrade import state, seed

PRIOR = "ca2af5af108ce9188b0d720fee745ac1b95488d5"


def test_t42_t47_retain_m5_grants_quota_and_history(tmp_path, record_property):
    with empty() as (db, schema):
        seed(tmp_path, schema, PRIOR, "legacy_portfolio.py")
        before = state(db)
        assert before["revision"] == "0009"

        def fault(conn, cursor, query, params, ctx, many):
            if query.startswith("UPDATE alembic_version"):
                conn.exec_driver_sql("SELECT 1/0")

        event.listen(db, "before_cursor_execute", fault)
        with pytest.raises(DBAPIError):
            migrate(db)
        event.remove(db, "before_cursor_execute", fault)
        assert state(db) == before
        for kind, status in (
            ("runs", "running"),
            ("turns", "queued"),
            ("_m2_calls", "reserved"),
            ("_attempts", "dispatching"),
        ):
            with db.begin() as c:
                c.exec_driver_sql(
                    "INSERT INTO resources VALUES (%s,'in-flight',1,jsonb_build_object('state',%s::text),'{}','test')",
                    (kind, status),
                )
            with pytest.raises(RuntimeError, match="Drain"):
                migrate(db)
            with db.begin() as c:
                c.exec_driver_sql("DELETE FROM resources WHERE id='in-flight'")
            assert state(db) == before
        migrate(db)
        assert state(db) == before | dict(revision="0010", views=0)
        k = Kernel(db, Settings(tmp_path / "files", tmp_path / "receiver", m4=True))
        [done] = k.rows("applications")
        assert done["data"]["delivery_state"] == "accepted"
        assert not done["meta"]["policy"].get("spawn")
        assert k.rows("conversations")[0]["data"]["has_draft"]
        assert all(
            not k.rows(kind)
            for kind in (
                "mandates",
                "signals",
                "disclosures",
                "facets",
                "recipes",
                "licenses",
                "retrievals",
            )
        )
        with pair(k) as c:
            view = c.get("snapshot").json()["portfolio"]
            assert not view["todos"] and not view["holds"]
            assert len(view["usage"]) == 6 and len(view["queue"]) == 2
            assert "Private draft" not in str(view)
        record_property(
            "portfolio_upgrade",
            dict(source=PRIOR, revision="0010", watermark=before["watermark"], charges=6, rollback=True),
        )
