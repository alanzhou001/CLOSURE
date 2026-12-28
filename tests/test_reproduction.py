"""T32, T39, T41. Generated data only. Real publication selected after freeze."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from closure import crew_tools, crosscheck, goals, runner
from closure.core import DomainError, digest
from tests.test_m4_apply import loopback
from tests.test_m4_intakes import read
from tests.test_teamwork import approve, decide, fixture, propose, work


def study():
    return dict(
        source="https://example.org/example",
        locator="synthetic table",
        table="group,reference\nN,25.033333\nS,14.812346\n",
        dictionary="scenario 为分组，amount 为观测值，完整样本。",
        tolerance="0.000001",
        group="scenario",
        value="amount",
        metric="mean",
    )


DATA = "scenario,amount\nN,0.1\nS,14.812345\nN,20\nN,10\n"


def doc(k, **cfg):
    d = work(k, DATA, study=study() | cfg, columns=[])
    d["tasks"][0].update(method="study", objective="复算固定样本分组均值")
    d["criteria"][0].update(text=crew_tools.METHODS["study"])
    return d


@pytest.mark.parametrize("metric", ["count", "sum", "mean", "min", "max"])
def test_t39_script_tolerance_independent_oracle(metric, tmp_path):
    spec = study() | dict(metric=metric)
    tool = crew_tools.reproduce(DATA, spec)
    assert tool == crosscheck.study(DATA, spec)
    script = tmp_path / "replication.py"
    csv = tmp_path / "measurements.csv"
    script.write_text(tool["script"])
    csv.write_text(DATA)
    assert (
        json.loads(
            subprocess.check_output(
                [sys.executable, "-I", "-S", str(script), str(csv), "scenario", "amount", metric],
                cwd=tmp_path,
                timeout=5,
                env={},
            )
        )
        == tool["rows"]
    )
    if metric == "mean":
        assert tool["comparison"] == [
            dict(group="N", reference="25.033333", delta="-15", reproduced=False),
            dict(group="S", reference="14.812346", delta="-0.000001", reproduced=True),
        ]
    for bad in (
        dict(table="group,reference\nN,12\nN,5\n"),
        dict(tolerance="-1"),
        dict(locator="  "),
        dict(source="https://abc@private.test"),
    ):
        with pytest.raises(ValueError):
            crew_tools.reproduce(DATA, spec | bad)


@pytest.mark.parametrize("breakpoint", ["data", "citation", "signed"])
def test_t32_t39_t41_independent_proof_and_broken_citation(kernel, tmp_path, monkeypatch, breakpoint):
    k = kernel
    a, calls, _ = fixture(k, tmp_path, monkeypatch)
    q = propose(k, a, doc(k))
    approve(k, a, q)
    with loopback(k):
        runner.tick(k, True)
    record = read(k, a, q["intake_id"])["delivery"]
    assert record["state"] == "submitted"
    assert "25.033333" not in str(calls[:4])
    assert "25.033333" in str(calls[5]) and "10.033333" in str(calls[5])
    result = json.loads(record["tasks"][0]["output"])
    assert record["tasks"][0]["reader"]["source"] == q["review"]["work"]["material"]
    assert result["evidence"]["comparison"][0]["reproduced"] is False
    if breakpoint == "signed":
        decide(k, a, record)
        assert k.rows("missions")[0]["data"]["complete"]
    artifact = next(a for a in k.rows("artifacts") if "citation" in a["meta"])
    if breakpoint == "data":

        def replace(tx):
            tx.touch(tx.get("artifacts", artifact["id"]))["data"]["stale"] = True

        k.atomic(replace)
    else:
        # Removing an independently stored citation invalidates even signed results.
        path = Path(k.settings.files) / result["evidence"]["citation"]
        assert path.is_file() and digest(json.loads(path.read_bytes()))
        path.unlink()
    k.atomic(lambda tx: goals.refresh(tx, artifact["data"]["project_id"]))
    updated = read(k, a, q["intake_id"])["delivery"]
    assert updated["state"] == "stale" and not updated["summary"]
    assert k.rows("applications")[0]["data"]["delivery_state"] == "stale"
    assert not k.rows("missions")[0]["data"]["complete"]
    assert not any(t["current"] for t in updated["tasks"])
    with pytest.raises(DomainError):
        decide(k, a, record)
    assert len(k.rows("reviews")) == 2 and len(calls) == 6
