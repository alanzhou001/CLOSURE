import json
import shutil
from pathlib import Path
import pytest
from sqlalchemy.exc import IntegrityError, DBAPIError
from pydantic import ValidationError
from closure.db import migrate
from closure.contract import types, ROOT
from scripts.check_plan import check_plan


def test_t01_mapping(tmp_path):
    for folder in ("contracts", "docs", "examples"):
        shutil.copytree(ROOT / folder, tmp_path / folder)
    check_plan(tmp_path)
    p = tmp_path / "contracts/tasks.json"
    doc = json.loads(p.read_text())
    doc["test_gate"]["T09"]["at"] = "M1-01"
    p.write_text(json.dumps(doc))
    with pytest.raises(ValueError):
        check_plan(tmp_path)


def test_t01_types():
    samples = json.loads((ROOT / "examples/schema-cases.json").read_text())
    assert len(samples) == 268
    for s in samples:
        model = types[s["definition"]]
        if not s["valid"]:
            with pytest.raises(ValidationError):
                model.model_validate(s["data"])
        else:
            assert model.model_validate(s["data"]).root == s["data"]


def test_t01_migrations(database):
    with database.begin() as c:
        assert c.exec_driver_sql("SELECT current_setting('server_version_num')::int").scalar() >= 160000
        c.exec_driver_sql("INSERT INTO control(id,seq) VALUES (1,7)")
    with pytest.raises(DBAPIError), database.begin() as c:
        c.exec_driver_sql("ALTER TABLE control ADD COLUMN interrupted int")
        c.exec_driver_sql("UPDATE control SET seq=8")
        c.exec_driver_sql("SELECT 1/0")
    with database.connect() as c:
        assert c.exec_driver_sql("SELECT seq FROM control").scalar() == 7
        assert not c.exec_driver_sql(
            "SELECT 1 FROM information_schema.columns WHERE table_schema=current_schema() and table_name='control' and column_name='interrupted'"
        ).first()
    for bad in [
        "INSERT INTO snapshot_refs VALUES ('a',null,null)",
        "INSERT INTO snapshot_refs VALUES ('a','b','c')",
        "INSERT INTO reviews VALUES ('a','b',null,'pending')",
        "INSERT INTO graph_edges VALUES ('a',1,'b','c')",
        "INSERT INTO missions VALUES ('a','b')",
        "INSERT INTO projects VALUES ('a','missing')",
        "INSERT INTO runs VALUES ('r','t',1,'running',null),('r2','t',2,'queued',null)",
        "INSERT INTO effect_attempts VALUES ('s','i','p','dispatching'),('s2','j','p','confirmed')",
    ]:
        with pytest.raises(IntegrityError), database.begin() as c:
            c.exec_driver_sql(bad)
    with database.connect() as c:
        assert {
            r[0]
            for r in c.exec_driver_sql(
                "select indexname from pg_indexes where schemaname=current_schema()"
            )
        } >= {"snap_knowledge", "snap_artifact", "use_approval_once", "task_one_active"}
    migrate(database, down=True)
    with database.connect() as c:
        assert c.exec_driver_sql("SELECT to_regclass('control')").scalar() is None
    migrate(database)
    with database.connect() as c:
        assert c.exec_driver_sql("SELECT count(*) FROM control").scalar() == 0
