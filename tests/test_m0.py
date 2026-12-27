import json
import shutil

import pytest
from closure.contract import ROOT, types
from closure.db import migrate
from pydantic import ValidationError
from sqlalchemy.exc import DBAPIError, IntegrityError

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
    assert len(samples) == 320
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


@pytest.mark.parametrize("mutation", ["swap", "prerequisite", "unknown", "phase"])
def test_t01_negative_control(tmp_path, monkeypatch, mutation):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    from scripts.validate import check_contracts

    for folder in ("contracts", "docs", "examples"):
        shutil.copytree(ROOT / folder, tmp_path / folder)
    plan = mutation in ("swap", "prerequisite")
    path = tmp_path / "contracts" / ("tasks.json" if plan else "commands.json")
    doc = json.loads(path.read_text())
    if mutation == "swap":
        for row in doc["tasks"]:
            row["acceptance"] = [{"T02": "T16", "T16": "T02"}.get(t, t) for t in row["acceptance"]]
        g = doc["test_gate"]
        g["T02"], g["T16"] = g["T16"], g["T02"]
    elif mutation == "prerequisite":
        next(r for r in doc["tasks"] if r["id"] == "M1-10b")["depends_on"].remove("M1-09b")
    elif mutation == "unknown":
        doc["commands"]["fake.create"] = doc["commands"]["space.create"]
    else:
        doc["commands"]["team.create"]["min_phase"] = "M2"
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError):
        if plan:
            check_plan(tmp_path)
        else:
            check_contracts(tmp_path, (tmp_path / "docs/04-Interfaces.md").read_text())


def test_t01_state_formats():
    from closure.contract import STATES, check

    assert "succeeded" in STATES["TaskState"]["verifying"]
    assert "succeeded" not in STATES["TaskState"]["running"]
    assert STATES["TaskState"]["succeeded"] == []
    samples = json.loads((ROOT / "examples/schema-cases.json").read_text())
    event = next(x["data"] for x in samples if x["valid"] and x["definition"] == "Event")
    for override in [dict(ts="2026-02-30T02:30:00Z"), dict(event_id="not-a-uuid")]:
        with pytest.raises(ValidationError):
            check("Event", event | override)
