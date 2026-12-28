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


def test_t32_t39_t41_publish_cells_instead_of_unchecked_claims(kernel, tmp_path, monkeypatch):
    """A correct value can be associated with the wrong label in free text."""
    k = kernel
    a, calls, _ = fixture(k, tmp_path, monkeypatch)
    original = crew_tools.artifact
    wrong = "N（南区）25.033333，完全一致，数据来自另一个研究。"

    def mislabel(method, report, receipt, result):
        return original(method, {**report, "finding": wrong}, receipt, result)

    monkeypatch.setattr(crew_tools, "artifact", mislabel)
    entry = propose(k, a, doc(k, dictionary="N=北区、S=南区"))
    approve(k, a, entry)
    with loopback(k):
        runner.tick(k, True)
    report = read(k, a, entry["intake_id"])["delivery"]
    assert report["state"] == "submitted" and len(calls) == 6
    # Do not silently edit the raw record or publish the unverified text.
    assert all(json.loads(t["output"])["finding"] == wrong for t in report["tasks"])
    assert wrong not in report["summary"] and "N（南区）" not in report["summary"]
    assert "1/2 项相符，1 项超出容差" in report["summary"]
    assert report["summary"].count("N（北区）") == 1
    for task in report["tasks"]:
        n, s = task["figures"]
        assert "N（北区）" in n and "复算 10.033333" in n and "超出容差" in n
        assert "S（南区）" in s and "复算 14.812345" in s and s.endswith("相符")
    altered = dict(report, summary=wrong)
    altered["digest"] = digest({k: v for k, v in altered.items() if k != "digest"})
    with pytest.raises(DomainError, match="交付内容已更新|APPROVAL_STALE"):
        decide(k, a, altered)
    assert not k.rows("missions")[0]["data"]["complete"]
    decide(k, a, report)
    assert k.rows("missions")[0]["data"]["complete"]


def test_t32_t39_t41_dictionary_grid_and_declared_contrast():
    from closure.study_brief import render

    spec = study() | dict(
        dictionary="组别 X=北、Y=南，指标 H=高度、L=长度。",
        table="group,reference\nYL,4\nYH,9\nXL,6\nXH,1\n",
    )
    data = "scenario,amount\nYH,9\nXL,6\nYL,4\nXH,1\n"
    t = crew_tools.reproduce(data, spec)
    assert t == crosscheck.study(data, spec)
    objective = "另算 Y−X 的差值"
    refs = [dict(method="study", data=t, finding="把高和长颠倒"), dict(method="study", data=t)]
    title, rows, citations = render("synthesis", dict(references=refs), objective)
    assert citations == (t["citation"],)
    assert "4/4" in title and len(rows) == 6
    assert [r.split(" · ")[0] for r in rows[:4]] == [
        "XH（北 / 高度）",
        "YH（南 / 高度）",
        "XL（北 / 长度）",
        "YL（南 / 长度）",
    ]
    assert "YH − XH = 8.000000" in rows[4]
    assert "YL − XL = -2.000000" in rows[5]
    assert len(render("study", t, "只复算均值")[1]) == 4
    assert len(render("study", t, "两个方向 X−Y 和 Y−X")[1]) == 4
    assert (
        render("synthesis", dict(references=[refs[0] | dict(selection={"selected": False})]), objective)
        is None
    )
    with pytest.raises(ValueError, match="conflicting"):
        render(
            "synthesis",
            dict(references=[refs[0], dict(method="study", data=t | dict(rows=t["rows"][1:]))]),
            objective,
        )
    with pytest.raises(ValueError, match="unmatched"):
        render("study", t | dict(rows=t["rows"][1:]), objective)


@pytest.mark.parametrize(
    ("mapping", "codes"),
    [
        ("N=甲、N=乙、S=丙", ["N", "S"]),
        ("P=甲、Q=乙、X=长、Y=宽", ["PX", "PY", "QX"]),
        ("A=长、AB=短、C=早、BC=晚", ["ABC", "AC"]),
        ("没有签认的标签", ["K", "L"]),
    ],
)
def test_t39_ambiguous_labels_do_not_guess(mapping, codes):
    from closure.study_brief import labels

    assert labels(mapping, codes) == ({}, {})
