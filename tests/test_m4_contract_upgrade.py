"""T24, T28. A 1.2 owner session retains its history, without inheriting a paid plan."""

import io
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest
from sqlalchemy import event
from sqlalchemy.exc import DBAPIError

from closure import model_access
from closure.contract import ROOT
from closure.core import digest
from closure.db import migrate
from closure.kernel import Kernel, Settings
from tests.test_api import pair, write
from tests.test_m4_dialogue import read
from tests.test_m4_intakes import draft
from tests.test_m4_upgrade import empty

PRIOR = "4a8062ef76572d0832d9d40bf5cb35a77fd93c23"


def seed(root, schema, revision=PRIOR, driver="legacy_dialogue.py"):
    tree = root / "archive"
    files = subprocess.check_output(
        ["git", "archive", revision, "backend", "tests", "migrations", "contracts", "examples"], cwd=ROOT
    )
    with tarfile.open(fileobj=io.BytesIO(files)) as tf:
        tf.extractall(tree, filter="data")
    subprocess.run(
        [sys.executable, "-I", str(Path(__file__).with_name(driver)), str(root), schema],
        check=True,
        cwd=tree,
        timeout=60,
        env={"CLOSURE_TEST_URL": os.environ["CLOSURE_TEST_URL"]},
    )


def state(db):
    with db.connect() as c:
        sql = c.exec_driver_sql
        return dict(
            revision=sql("SELECT version_num FROM alembic_version").scalar_one(),
            views=sql("SELECT count(*) FROM views").scalar_one(),
            records=digest(
                [list(r) for r in sql("SELECT kind,id,version,data,meta FROM resources ORDER BY kind,id")]
            ),
            watermark=sql("SELECT seq FROM control").scalar_one(),
        )


def test_t24_t28_upgrade_dialogue_rolls_back_and_preserves_history(tmp_path, record_property):
    with empty() as (db, schema):
        seed(tmp_path, schema)
        before = state(db)
        assert before["revision"] == "0006"

        def fault(conn, cursor, query, params, ctx, many):
            if query.startswith("UPDATE alembic_version"):
                conn.exec_driver_sql("SELECT 1/0")

        event.listen(db, "before_cursor_execute", fault)
        with pytest.raises(DBAPIError):
            migrate(db)
        event.remove(db, "before_cursor_execute", fault)
        assert state(db) == before
        with db.begin() as c:
            c.exec_driver_sql(
                "INSERT INTO resources VALUES ('turns','in-flight',1,'{\"state\":\"running\"}','{}','test')"
            )
        with pytest.raises(RuntimeError, match="Drain"):
            migrate(db)
        with db.begin() as c:
            c.exec_driver_sql("DELETE FROM resources WHERE kind='turns' AND id='in-flight'")
        assert state(db) == before
        migrate(db)
        after = state(db)
        assert after == before | dict(revision="0009", views=0)
        k = Kernel(db, Settings(tmp_path / "files", tmp_path / "receiver", m4=True))
        k.settings.models = model_access.Vault(tmp_path.resolve() / "model-keys")
        conversation = k.rows("conversations")[0]
        scope = dict(identity_id=conversation["data"]["identity_id"], conversation_id=conversation["id"])
        assert len(k.rows("_m2_calls")) == len(k.rows("turns")) == 2
        assert not k.rows("model_accounts") and not k.rows("projects")
        with pair(k) as client:
            assert client.get("snapshot").status_code == 200
            client.headers["X-CSRF-Token"] = client.get("session/csrf").json()["csrf_token"]
            old = write(
                client, "space.create", {"name": "stale"}, headers={"X-Closure-Contract": "1.2.0"}
            )
            assert old.status_code == 400 and not k.rows("spaces")
            catalog = client.get("models").json()
            assert catalog["managed"] and not catalog["keys"] and catalog["calls"] == 0
            h = read(client, scope).json()
            assert h["handoff"]["intent"] == "Compare the groups." and "MAPLE" in str(h)
            source = scope | {k: h["handoff"][k] for k in ("source_turn_id", "prepared_at")}
            form = dict(draft=draft(goal="Work on the local copy"), source=source)
            posted = write(client, "intake.open", form)
            assert posted.status_code == 200
            assert write(client, "intake.open", form).status_code == 409
            assert len(k.rows("intakes")) == 1 and not k.rows("projects")
            assert len(k.rows("_m2_calls")) == len(k.rows("turns")) == 2
            brief = k.rows("intakes")[0]
            assert (
                "MAPLE" not in str(brief)
                and brief["meta"]["history"][0]["draft"]["goal"] == h["handoff"]["intent"]
            )
            record_property(
                "upgrade", dict(source=PRIOR, before=before, after=after, old_client=old.status_code)
            )


def test_t24_t30_upgrade_13_receipts_reviews_and_append(tmp_path, record_property):
    from tests.test_m4_conversation_projects import append, apply, prepare, review
    from tests.test_m4_intakes import read as read_intake

    prior = "5c16384768d62f9b2824380762d9fa4f42fa644c"
    with empty() as (db, schema):
        seed(tmp_path, schema, prior, "legacy_commission.py")
        before = state(db)
        assert before["revision"] == "0007"

        def fail(conn, cursor, query, params, ctx, many):
            if query.startswith("UPDATE alembic_version"):
                conn.exec_driver_sql("SELECT 1/0")

        event.listen(db, "before_cursor_execute", fail)
        with pytest.raises(DBAPIError):
            migrate(db)
        event.remove(db, "before_cursor_execute", fail)
        assert state(db) == before
        with db.begin() as c:
            c.exec_driver_sql(
                """INSERT INTO resources VALUES ('_m2_calls','waiting',1,'{"state":"reserved"}','{}','test')"""
            )
        with pytest.raises(RuntimeError, match="Drain"):
            migrate(db)
        with db.begin() as c:
            c.exec_driver_sql("DELETE FROM resources WHERE kind='_m2_calls' AND id='waiting'")
        assert state(db) == before
        migrate(db)
        after = state(db)
        assert after == before | dict(revision="0009", views=0)
        k = Kernel(db, Settings(tmp_path / "files", tmp_path / "receiver", m4=True))
        a, thread = prepare(k)
        [old] = k.rows("applications")
        first = old["data"]
        assert "operation" not in first and first["graph_revision"] == 1
        with pair(k) as client:
            assert client.get("snapshot").status_code == 200
            client.headers["X-CSRF-Token"] = client.get("session/csrf").json()["csrf_token"]
            assert (
                write(
                    client, "space.create", {"name": "old"}, headers={"X-Closure-Contract": "1.3.0"}
                ).status_code
                == 400
            )
        pending = next(i for i in k.rows("intakes") if i["data"]["state"] == "review")
        assert apply(k, a, read_intake(k, a, pending["id"]))["operation"] == "create"
        extra = apply(k, a, review(k, a, thread, append(k, first)))
        assert extra["project_id"] == first["project_id"] and extra["graph_revision"] == 2
        assert extra["operation"] == "append" and k.row("applications", old["id"]) == old
        assert len(k.rows("projects")) == 2 and len(k.rows("applications")) == 3
        with pytest.raises(RuntimeError, match="Preserve conversation"):
            migrate(db, down=True)
        assert state(db)["revision"] == "0009" and not k.rows("turns")
        record_property(
            "commission_upgrade",
            dict(prior=prior, before=before, after=after, legacy=True, pending=True, append=True),
        )


def test_t24_t31_upgrade_14_no_silent_authority(tmp_path):
    from tests.test_m4_intakes import managed, read as detail
    from tests.test_m4_conversation_projects import approve
    from closure.core import DomainError

    prior = "5b59c37cb210add0d434cbcd9b3526d0733e41ec"
    with empty() as (db, schema):
        seed(tmp_path, schema, prior, "legacy_work.py")
        before = state(db)
        assert before["revision"] == "0008"

        def interrupt(conn, cursor, query, params, ctx, many):
            if query.startswith("UPDATE alembic_version"):
                conn.exec_driver_sql("SELECT 1/0")

        event.listen(db, "before_cursor_execute", interrupt)
        with pytest.raises(DBAPIError):
            migrate(db)
        event.remove(db, "before_cursor_execute", interrupt)
        assert state(db) == before
        for kind, value in [
            ("runs", "running"),
            ("turns", "queued"),
            ("_m2_calls", "reserved"),
            ("_attempts", "dispatching"),
        ]:
            with db.begin() as conn:
                conn.exec_driver_sql(
                    "INSERT INTO resources VALUES (%s,'pending-migration',1,jsonb_build_object('state',%s::text),'{}','test')",
                    (kind, value),
                )
            with pytest.raises(RuntimeError, match="Drain"):
                migrate(db)
            with db.begin() as conn:
                conn.exec_driver_sql("DELETE FROM resources WHERE id='pending-migration'")
            assert state(db) == before
        migrate(db)
        assert state(db) == before | dict(revision="0009", views=0)
        k = Kernel(db, Settings(tmp_path / "files", tmp_path / "receiver", m4=True))
        actor = managed(k)
        [existing] = k.rows("applications")
        assert "team_id" not in existing["data"] and "work" not in existing["meta"]
        assert not k.rows("turns") and not k.rows("model_accounts")
        [pending] = [p for p in k.rows("proposals") if p["data"]["state"] == "pending"]
        current = detail(k, actor, pending["data"]["intake_id"])
        assert "orchestration" not in current["draft"]
        from tests.test_m4_conversation_projects import command

        # A pending local plan must not gain any team or network authority
        # during migration. Explicit local-only approval still works.
        with pytest.raises(DomainError) as err:
            approve(k, actor, current, body=dict(command(current), execution_digest="0" * 64))
        assert err.value.code == "APPROVAL_STALE"
        assert k.rows("applications") == [existing] and not k.rows("turns")
        approve(k, actor, current)
        assert len(k.rows("applications")) == 2 and not k.rows("turns")
        assert all("work" not in p["meta"] and "team_id" not in p["data"] for p in k.rows("applications"))
        assert not any(c["data"]["mode"] == "managed" for c in k.rows("capabilities"))
