"""T24 and T25. Migrate actual pinned legacy state, including an accepted file and an unknown charge."""

from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.exc import DBAPIError

from closure import backup
from closure.contract import API, ROOT
from closure.core import DomainError, digest, uid
from closure.db import connect, migrate
from closure.kernel import Kernel, Settings
from tests.test_api import pair, write

BASELINE = "de34251403f11db611ef531903ebae890d6f85cc"


@contextmanager
def empty():
    url = os.environ["CLOSURE_TEST_URL"]
    schema = "t24_" + uid().replace("-", "")
    admin = create_engine(url)
    engine = connect(url, schema)
    try:
        with admin.begin() as c:
            c.exec_driver_sql("CREATE SCHEMA " + schema)
        yield engine, schema
    finally:
        engine.dispose()
        with admin.begin() as c:
            c.exec_driver_sql("DROP SCHEMA " + schema + " CASCADE")
        admin.dispose()


def legacy(root, source, copy):
    tree = root / "baseline"
    data = subprocess.check_output(
        ["git", "archive", BASELINE, "backend", "migrations", "tests", "contracts", "examples"], cwd=ROOT
    )
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        archive.extractall(tree, filter="data")
    output = subprocess.check_output(
        [
            sys.executable,
            "-I",
            str(Path(__file__).with_name("legacy_workspace.py")),
            str(root),
            source,
            copy,
        ],
        cwd=tree,
        text=True,
        timeout=60,
    )
    return json.loads(output)


def state(engine):
    with engine.connect() as c:
        sql = c.exec_driver_sql
        baseline = sql("""SELECT kind,id,version,data FROM resources
             WHERE kind IN ('artifacts','tasks','reviews','_charges','budgets','reservations')
             ORDER BY kind,id""").all()
        return dict(
            revision=sql("SELECT version_num FROM alembic_version").scalar_one(),
            accepted=sql(
                "SELECT count(*) FROM resources WHERE kind='tasks' AND data->>'state'='succeeded'"
            ).scalar_one(),
            unknown=sql(
                "SELECT count(*) FROM resources WHERE kind='_charges' AND data->>'state'='unknown'"
            ).scalar_one(),
            frozen=sql(
                "SELECT sum((data->>'unsettled')::int) FROM resources WHERE kind='budgets'"
            ).scalar_one(),
            watermark=sql("SELECT seq FROM control").scalar(),
            records=digest([list(row) for row in baseline]),
            tickets=sql("SELECT count(*) FROM tokens WHERE NOT revoked").scalar_one(),
        )


def test_t24_t25_old_and_fresh_upgrade_interruption_and_recovery(tmp_path):
    with empty() as (db, name), empty() as (clone, copy), empty() as (new, _):
        tickets, run, cursor = legacy(tmp_path, name, copy)
        before = state(db)
        assert before["revision"] == "0002" and before["tickets"] >= len(tickets)
        assert before["unknown"] == before["frozen"] == before["accepted"] == 1
        assert state(clone)["records"] == before["records"]
        assert cursor == before["watermark"]

        def interrupt(conn, cur, query, params, ctx, many):
            if query.startswith("UPDATE alembic_version"):
                conn.exec_driver_sql("SELECT 1/0")

        event.listen(db, "before_cursor_execute", interrupt)
        with pytest.raises(DBAPIError):
            migrate(db)
        event.remove(db, "before_cursor_execute", interrupt)
        assert state(db) == before
        with db.begin() as c:
            c.exec_driver_sql(
                "INSERT INTO resources VALUES ('_m2_calls','reserved',1,'{\"state\":\"reserved\"}','{}','test')"
            )
        with pytest.raises(RuntimeError, match="Drain"):
            migrate(db)
        with db.begin() as c:
            c.exec_driver_sql("DELETE FROM resources WHERE kind='_m2_calls' AND id='reserved'")
        assert state(db) == before
        migrate(db)
        migrate(clone)
        migrate(new)
        after = state(db)
        assert after["revision"] == state(new)["revision"] == backup.REVISION
        assert after["revision"] != "0002"
        assert after["tickets"] == 0
        assert after["records"] == state(clone)["records"] == before["records"]
        assert after["watermark"] >= before["watermark"]
        migrate(db)
        assert state(db) == after
        with pytest.raises(RuntimeError, match="isolated legacy copy"):
            migrate(db, down=True)
        assert state(db) == after
        kernel = Kernel(db, Settings(tmp_path / "old-files", tmp_path / "unused"))
        mapped = kernel.rows("participations")
        assert len(mapped) == len(kernel.rows("agents")) == len(kernel.rows("identities")) == 2
        assert len({a["data"]["identity_id"] for a in mapped}) == 2
        assert {a["data"]["name"] for a in kernel.rows("identities")} == {"Analyst"}
        assert {p["data"]["agent_id"] for p in mapped} == {a["id"] for a in kernel.rows("agents")}
        assert kernel.row("runs", run)["data"]["state"] == "cancelled"
        [bill] = [r for r in kernel.rows("_charges") if r["data"]["run_id"] == run]
        assert bill["data"]["state"] == "unknown"
        for key in tickets:
            with pytest.raises(DomainError):
                kernel.authenticate(key)
        with pytest.raises(DomainError):
            kernel.pair(tickets[-1])
        assert all(not w["meta"].get("bound") for w in kernel.rows("workers"))
        isolated = Kernel(clone, Settings(tmp_path / "old-copy", tmp_path / "unused"))
        with pytest.raises(DomainError, match="FEATURE_DISABLED"):
            isolated.pairing()
        with pytest.raises(DomainError, match="EVIDENCE_MISMATCH"):
            backup.readback(tmp_path / "old-backup", new, tmp_path / "wrong-reader")
        actor = kernel.authenticate(kernel.pair(kernel.pairing()))
        saved = backup.save(kernel, actor, tmp_path / "new-backup", recovery=True)
        info = backup.restore(
            saved, new, tmp_path / "new-copy", manifest_sha256=backup.sha(saved / "manifest.json")
        )
        assert info["pending"]["charges"] and info["schema"] == backup.REVISION
        assert info["app"] == API["info"]["version"]
        restored = state(new)
        assert restored["unknown"] == restored["frozen"] == restored["accepted"] == 1
        recovered = Kernel(new, Settings(tmp_path / "new-copy", tmp_path / "unused"))
        assert recovered.rows("system")[0]["data"]["paused"]
        assert recovered.rows("system")[0]["meta"]["recovery_id"]
        # Check every business row, including versions and private metadata.
        # This fixture only has settled/blocked tasks. Only the account freeze
        # can change these records during recovery quarantine.
        compared = {}
        for kind in (
            "tasks",
            "runs",
            "reviews",
            "artifacts",
            "_charges",
            "reservations",
            "participations",
            "identities",
            "budgets",
        ):
            expected = kernel.rows(kind)
            if kind == "budgets":
                for row in expected:
                    row["data"]["frozen"] = True
                    row["version"] += 1
            assert expected == recovered.rows(kind), kind
            compared[kind] = len(expected)
        for obj in kernel.rows("artifacts"):
            filename = obj["data"]["sha256"]
            assert (
                backup.sha(tmp_path / "old-copy" / filename)
                == backup.sha(tmp_path / "new-copy" / filename)
                == filename
            )
        if folder := os.getenv("CLOSURE_EVIDENCE"):
            (Path(folder) / "t24.json").write_text(
                json.dumps(
                    dict(
                        baseline=BASELINE,
                        before=before,
                        interrupted_rolled_back=True,
                        after=after,
                        legacy_locked=state(clone),
                        restored=restored,
                        denied=len(tickets),
                        identity_mapping=dict(
                            old_agents=len(mapped),
                            unique_profiles=len({p["data"]["identity_id"] for p in mapped}),
                            names=len({a["data"]["name"] for a in kernel.rows("identities")}),
                        ),
                        recovery_comparison=compared,
                        recovery_differences=["budgets.frozen", "budgets.version"],
                    ),
                    indent=2,
                )
            )


def test_t24_old_client_cannot_write_even_with_current_owner_cookie(kernel):
    assert API["info"]["version"] == "1.4.0"
    with pair(kernel) as owner:
        owner.headers["X-CSRF-Token"] = owner.get("session/csrf").json()["csrf_token"]
        stale = write(owner, "space.create", {"name": "bad"}, headers={"X-Closure-Contract": "1.1.1"})
        assert stale.status_code == 400 and stale.json()["code"] == "BAD_REQUEST"
        assert not kernel.rows("spaces")
        assert write(owner, "space.create", {"name": "new"}).status_code == 200
