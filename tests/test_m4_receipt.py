"""T26 and T27. Recompute public sample requests, never contact a provider."""

import asyncio
import json

import httpx
import pytest

from closure import chat_gateway
from closure.contract import ROOT
from scripts.verify_m4 import validate
from tests.test_m4_connections import data, frames


def published():
    return json.loads((ROOT / "docs/results/m4-trial.json").read_text())


def test_t26_t27_public_sample_exact_requests_routes_and_receipts():
    sample = published()
    assert sample["source"] == "fec6199329e76f4c96bafb39e6ded4127f3388fe"
    assert validate(sample) == 132
    assert sum(row["input_tokens"] for row in sample["calls"]) == 276
    assert sum(row["output_tokens"] for row in sample["calls"]) == 39
    assert "dialogue" not in sample["verification"]
    assert "attachment" not in sample["verification"]


@pytest.mark.parametrize("fault", ["context", "route", "usage", "duplicate", "ack", "counter", "file"])
def test_t26_t27_public_sample_rejects_mismatched_evidence(fault):
    report = published()
    proof = report["verification"]
    if fault == "context":
        proof["corrected"] += 1
    elif fault == "route":
        report["calls"][4]["connection"] = report["calls"][1]["connection"]
    elif fault == "usage":
        report["calls"][2]["input_tokens"] += 10
    elif fault == "duplicate":
        report["calls"][0]["receipt"] = report["calls"][1]["receipt"]
    elif fault == "counter":
        report["counts"]["after"] -= 1
    elif fault == "file":
        proof["file_digest"] = "0" * 64
    else:
        proof["disconnect"]["post_attempts"] += 1
    reason = {
        "context": "Request mismatch",
        "route": "Incorrect override",
        "usage": "Token price bound changed",
        "duplicate": "Missing or duplicate provider receipts",
        "ack": "Disconnect mismatch",
        "counter": "Unexpected attempt count",
        "file": "Wrong synthetic file",
    }
    with pytest.raises(RuntimeError) as exc:
        validate(report)
    assert str(exc.value) == reason[fault]


def test_t26_t27_stream_reader_with_recorded_usage_in_synthetic_frames():
    report = published()
    for text, row in zip(("OK", "OK", "Example response"), report["calls"][2:], strict=True):
        fragments = []

        async def on_text(value):
            fragments.append(value)

        chunks = list(frames(text, model=row["reported_model"]))
        chunks[-1]["usage"] = dict(
            prompt_tokens=row["input_tokens"], completion_tokens=row["output_tokens"]
        )
        response = httpx.Response(200, content=data(chunks))
        result = asyncio.run(chat_gateway.decode(response, "fixture-key", on_text))
        assert fragments[-1] == result.result["text"] == text
        assert result.input_tokens == row["input_tokens"] and result.output_tokens == row["output_tokens"]
        assert result.actual_micro_usd is None
