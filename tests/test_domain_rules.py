"""Independent counterexamples for the task, input and review boundaries."""

import base64
import json
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import pytest

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
CSV = EXAMPLES / "m1-reproduction"


@pytest.fixture
def examples():
    return json.loads((EXAMPLES / "handoffs.json").read_text())["records"]


def test_frozen_hashes_match_published_interoperability_examples(examples):
    from closure.knowledge import manifest_hash
    from closure.verification import candidate_hash

    snapshot = examples["manifest"]
    request = examples["request"]
    assert manifest_hash(snapshot) == request["input_manifest_hash"]
    assert candidate_hash(request) == examples["submit"]["payload"]["manifest_hash"]
    snapshot["stale"] = True
    assert manifest_hash(snapshot) == request["input_manifest_hash"]
    snapshot["bindings"][0]["auth_epoch"] += 1
    assert manifest_hash(snapshot) != request["input_manifest_hash"]
    request["reviewer_id"] = request["review_id"]
    assert candidate_hash(request) == request["manifest_hash"]
    request["required_checks"][1]["text"] += "!"
    assert candidate_hash(request) != request["manifest_hash"]


@pytest.mark.parametrize("edition", ["v1", "v2"])
def test_t15_calculation_and_exact_report_bytes(edition):
    from closure.verification import check_calculation, check_report

    oracle = json.loads((CSV / "oracle.json").read_text())[edition]
    source = (CSV / oracle["input"]).read_bytes()
    computed = json.dumps(oracle["A"]).encode()
    report = oracle["B"].encode()
    assert sha256(source).hexdigest() == oracle["input_sha256"]
    assert sha256(report).hexdigest() == oracle["B_sha256"]
    assert check_calculation(source, computed)
    assert check_report(computed, report)
    assert not check_report(computed, report.rstrip())
    assert not check_report(computed, report + b"extra")
    other = (CSV / ("v2.csv" if edition == "v1" else "v1.csv")).read_bytes()
    assert not check_calculation(other, computed)


@pytest.mark.parametrize(
    "candidate",
    [
        b'{"n":4,"sum":20,"mean":6.0}',
        b'{"n":4,"sum":20,"mean":6.0,"mean":5.0}',
        b'{"n":4,"sum":20,"mean":"5.0"}',
        b'{"n":4,"sum":20,"mean":NaN}',
        b"{",
        b"\xff",
    ],
)
def test_t15_false_or_malformed_results_never_satisfy_checker(candidate):
    from closure.verification import check_calculation

    assert not check_calculation((CSV / "v1.csv").read_bytes(), candidate)


def test_t15_no_hard_coded_average():
    from closure.verification import check_calculation

    assert check_calculation(b"x\n-5\n12\n4\n", b'{"n":3,"sum":11,"mean":3.7}')
    assert not check_calculation(b"x\n1\n", b'{"n":true,"sum":1,"mean":1.0}')


def test_t12_pass_requires_exact_key_coverage_and_matching_union(examples):
    from closure.verification import valid_checks

    req = examples["request"]
    sub = examples["submit"]["payload"]
    assert valid_checks(req, sub)
    for change in (
        lambda p: p["checks"].pop(),
        lambda p: p["checks"].append(deepcopy(p["checks"][0])),
        lambda p: p["checks"][0].update(key="invented"),
        lambda p: p["checks"][0].update(evidence=[]),
        lambda p: p["evidence"].pop(),
        lambda p: p["checks"][0]["evidence"][0].update(version=2),
        lambda p: p["checks"][1]["evidence"][0].update(sha256="0" * 64),
    ):
        body = deepcopy(sub)
        change(body)
        assert not valid_checks(req, body), body
    # Forging the same digest in every list defeats a union-only comparison.
    for check in sub["checks"]:
        check["evidence"][0]["sha256"] = "f" * 64
    sub["evidence"][0]["sha256"] = "f" * 64
    assert not valid_checks(req, sub)


def test_t12_failure_and_abstention_differ(examples):
    from closure.verification import valid_checks

    req = examples["request"]
    sub = examples["submit"]["payload"]
    sub.update(verdict="fail", checks=sub["checks"][:1])
    assert valid_checks(req, sub)
    sub.update(checks=[], evidence=[])
    assert not valid_checks(req, sub)
    sub.update(verdict="abstain")
    assert valid_checks(req, sub)


def test_t07_topological_order_accepts_diamond_and_rejects_back_edge():
    from closure.goals import topological

    nodes = ["join", "right", "start", "left"]
    edges = [("start", "left"), ("start", "right"), ("left", "join"), ("right", "join")]
    order = topological(nodes, edges)
    assert order == topological(nodes[::-1], edges[::-1])
    assert order[0] == "start"
    assert order[-1] == "join"
    assert sorted(order) == sorted(nodes)
    with pytest.raises(ValueError, match="start"):
        topological(nodes, [*edges, ("join", "start")])


def test_t07_input_identity_survives_renames_and_propagates_to_dependents():
    from closure.planning import input_hash

    first = input_hash(["0" * 64, "a" * 64], [])
    assert first == input_hash(["a" * 64, "0" * 64], [])
    second = input_hash(["b" * 64, "a" * 64], [])
    assert first != second
    assert input_hash([], [first]) != input_hash([], [second])
    assert input_hash([first], []) != input_hash([], [first])


def test_t06_file_roundtrip_size_mime_and_corruption(tmp_path):
    from closure.knowledge import read_file, stage_file

    source = b"x" * (1024 * 1024)
    payload = {"mime": "text/plain", "data_base64": base64.b64encode(source).decode()}
    digest = stage_file(tmp_path, payload)
    assert digest == sha256(source).hexdigest()
    assert stage_file(tmp_path, payload) == digest
    assert read_file(tmp_path, digest) == source
    files = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert len(files) == 1
    files[0].write_bytes(b"tampered")
    with pytest.raises(ValueError):
        read_file(tmp_path, digest)
    with pytest.raises(ValueError):
        stage_file(tmp_path, payload)
    for invalid in (
        {"data_base64": base64.b64encode(source + b"x").decode()},
        {"data_base64": "AB=="},
        {"data_base64": ""},
        {"data_base64": "%!"},
        {"mime": "application/x-executable"},
    ):
        with pytest.raises(ValueError):
            stage_file(tmp_path, payload | invalid)
