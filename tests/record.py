"""Opt-in pytest hooks for scripts/acceptance.py. Never serialize assertion values or tokens."""

import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
import pytest

records = {}
folder = Path(os.environ["CLOSURE_EVIDENCE"])


def short(value):
    return hashlib.sha256(str(value).encode()).hexdigest()[:14] if value else None


def pytest_runtest_logstart(nodeid, location):
    records[nodeid] = dict(test=nodeid, start=time.time(), checks=[], stages={})


def pytest_assertion_pass(item, lineno, orig, expl):
    # Pytest plugins may also have assertion rewriting enabled. Count only our tests.
    frame = sys._getframe(1)
    while (
        frame
        and frame.f_code.co_filename != str(item.path)
        and not frame.f_code.co_filename.endswith(".py")
    ):
        frame = frame.f_back
    while frame and any(
        part in frame.f_code.co_filename for part in ("_pytest/", "pluggy/", "<string>", "<frozen")
    ):
        frame = frame.f_back
    if frame:
        path = Path(frame.f_code.co_filename)
        if path.parent == Path(__file__).parent:
            records[item.nodeid]["checks"].append(
                {"file": path.name, "line": lineno, "assertion": short(orig)}
            )


def pytest_runtest_logreport(report):
    records[report.nodeid]["stages"][report.when] = dict(
        result=report.outcome, seconds=round(report.duration, 5)
    )
    records[report.nodeid]["end"] = time.time()
    for key, value in report.user_properties:
        if key in ("commission", "upgrade", "commission_upgrade", "conversation_append", "latency_us"):
            records[report.nodeid][key] = value


@pytest.fixture(autouse=True)
def trace(request):
    # Observations are read before the test schema is discarded.
    kernel = request.getfixturevalue("kernel") if "kernel" in request.fixturenames else None
    yield
    if kernel is None:
        return
    r = records[request.node.nodeid]
    with kernel.engine.connect() as db:
        sql = db.exec_driver_sql
        r["events"] = [
            dict(
                seq=e["seq"],
                type=e["type"],
                actor=e["actor"]["kind"],
                scope=short(e["scope_id"]),
                subject=short(e["subject"]["id"]),
                state=e["payload"]["state"],
                version=e["subject"]["version"],
            )
            for e in sql("SELECT payload FROM events ORDER BY seq").scalars()
        ]
        r["receipts"] = [
            dict(actor=principal.split(":")[0], operation=short(key), cursor=cursor)
            for principal, key, cursor in sql(
                "SELECT principal_id,key,cursor FROM commands ORDER BY cursor"
            )
        ]
        r["accounting"] = [
            dict(
                id=short(i),
                settled=d["settled"],
                reserved=d["reserved"],
                unsettled=d["unsettled"],
                unit=d["unit"],
            )
            for i, d in sql("SELECT id,data FROM resources WHERE kind='budgets'")
        ]
        r["charges"] = [
            dict(id=short(i), state=d["state"], actual=d.get("actual"), cap=d["cap"])
            for i, d in sql("SELECT id,data FROM resources WHERE kind='_charges'")
        ]
        r["delivery"] = dict(
            sql("SELECT count(*) AS total,count(*) FILTER(WHERE delivered) AS delivered FROM outbox")
            .mappings()
            .one()
        )
    journal = kernel.settings.receiver / "deliveries.jsonl"
    r["simulated_deliveries"] = len(journal.read_bytes().splitlines()) if journal.exists() else 0


def pytest_sessionfinish(session, exitstatus):
    folder.mkdir(parents=True, exist_ok=True)
    index = {}
    for name, r in records.items():
        r["status"] = (
            "failed"
            if any(v["result"] == "failed" for v in r["stages"].values())
            else (
                "passed"
                if all(
                    r["stages"].get(k, {}).get("result") == "passed"
                    for k in ("setup", "call", "teardown")
                )
                else "blocked"
            )
        )
        keys = re.findall(r"(?<=_)t(\d{2})(?=_)", name)
        if "test_t04_07" in name:
            keys.append("07")
        for k in set(keys or ["01"]):
            row = dict(r)
            if 28 <= int(k) <= 48:
                source = Path(name.split("::", 1)[0])
                row.update(
                    item=(
                        f"M4-{int(k) - 24:02d}"
                        if int(k) <= 33
                        else f"M6-{int(k) - 41:02d}"
                        if int(k) >= 42
                        else f"M5-{int(k) - 33:02d}"
                    ),
                    gate="T" + k,
                    environment="run.json",
                    scope="offline; synthetic fixtures; no provider",
                    input_sha256=hashlib.sha256(source.read_bytes() + name.encode()).hexdigest(),
                    reproduce=["python", "-m", "pytest", "-v", name],
                    expected="all recorded assertions pass",
                    evidence="assertions.json",
                    actual=r["status"],
                )
            index.setdefault("T" + k, []).append(row)
        for query, k in [
            ("old_run_write", "old_run_write"),
            ("actual_submission_order", "review_input_race"),
            ("ttl_unresolved", "ttl_unresolved"),
        ]:
            if query in name:
                index.setdefault(k, []).append(r)
    for k, subset in index.items():
        dest = folder.parent.parent / k / folder.name
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "assertions.json").write_text(json.dumps(subset, ensure_ascii=False, indent=1) + "\n")
    data = {name: {"status": r["status"], "assertions": len(r["checks"])} for name, r in records.items()}
    (folder / "pytest.json").write_text(json.dumps(data, indent=2) + "\n")
