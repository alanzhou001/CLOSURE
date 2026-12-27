"""Offline T26/T27 verification. Rebuild only public fixtures, never read a credential or call a provider."""

import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re

from closure import chat_gateway, conversations
from closure.core import digest, fingerprint, parse
from closure.gateway import REQUEST_CAP
from scripts.m4_live import POLICY, check, read, verify


def prompts(proof):
    a, b, corrected = (proof[k] for k in ("a", "b", "corrected"))
    check(10000 <= a < 40000 <= b < 70000 <= corrected < 100000, "Unexpected sample")
    return [
        f"Turn 1. Remember A={a} and B={b} and the marker in the file. Reply with exactly OK.",
        f"Turn 2. Correction: replace A with {corrected}. Keep B unchanged. Reply with exactly OK.",
        chat_gateway.PUBLIC_THIRD,
    ]


def attachment():
    return dict(name="marker.txt", text="CHECKPOINT=MAPLE", sha256=fingerprint("CHECKPOINT=MAPLE"))


def expected_inputs(proof):
    history = []
    yield chat_gateway.PROBE
    yield chat_gateway.PROBE
    for n, text in enumerate(prompts(proof)):
        history.append(conversations._input(dict(text=text, attachment=None if n else attachment())))
        yield history.copy()
        history.append(dict(role="assistant", content="OK"))


def validate(report):
    proof, calls, journal = report["verification"], report["calls"], report["journal"]
    counts = report["counts"]
    check(re.fullmatch("[0-9a-f]{40}", report["source"]), "Missing revision")
    check(report["status"] == proof["status"] == "passed", "Failed window")
    check(report["provider_pricing"] == POLICY, "Unexpected policy")
    check(report["policy"] == digest(POLICY | dict(expires=report["expires"])), "Policy mismatch")
    check(0 <= counts["before"] == counts["after"] - 5 <= 7, "Unexpected attempt count")
    check(counts["max_calls"] == 12 and counts["max_micro_usd"] == 100000, "Wrong authorization")
    check(counts["committed_micro_usd"] == counts["after"] * REQUEST_CAP, "Wrong reserve")
    checked = deepcopy(report)
    verify(checked, journal, proof)
    check(checked == report, "Token price bound changed")
    check(len({c["work"] for c in calls}) == len(calls), "Duplicate work")
    check(proof["automatic_calls"] == proof["projects"] == 0, "Unexpected side effect")
    check(proof["wrong_identity_status"] == 404, "Identity isolation failed")
    check(proof["file_digest"] == attachment()["sha256"], "Wrong synthetic file")
    check(proof["correction_turn"] == 2 and proof["answer_checked"], "Missing correction")
    check(re.fullmatch("[0-9a-f]{64}", proof["answer_digest"]), "Missing reply digest")
    check(
        proof["disconnect"]
        == dict(
            accepted_work_sha256=calls[3]["work"],
            observed_turns=2,
            post_attempts=1,
            receipt=calls[3]["receipt"],
            offline_ms=450,
            delivery="committed-ack-dropped",
        ),
        "Disconnect mismatch",
    )
    for i, (messages, row, entry) in enumerate(zip(expected_inputs(proof), calls, journal, strict=True)):
        check(chat_gateway.public_test(messages), "Outside public sample")
        request = chat_gateway.request(messages)
        check(sorted(request) == row["fields"], "Unexpected fields")
        check(digest(request) == row["request"] == entry["request"], "Request mismatch")
        check(
            entry["policy"] == report["policy"] and entry["provider"] == POLICY["provider"], "Wrong route"
        )
        check(
            parse(row["started_at"])
            <= parse(entry["at"])
            <= parse(row["ended_at"])
            < parse(report["expires"]),
            "Request outside window",
        )
        check(row["connection"] == calls[i % 2]["connection"], "Incorrect override")
        check(row["version"] == (1 if i < 2 else 2), "Incorrect route version")
        check(row["limit_micro_usd"] == row["limit"] * REQUEST_CAP, "Wrong limit")
        check(row["ceiling_micro_usd"] == REQUEST_CAP, "Wrong cap")
        check(0 <= row["input_tokens"] <= chat_gateway.MAX_BODY + 4096, "Invalid input usage")
        check(0 <= row["output_tokens"] <= chat_gateway.OUTPUT, "Invalid output usage")
        check(
            all(re.fullmatch(r"[a-f0-9]{64}", row[k]) for k in ("work", "connection", "receipt")),
            "Unexpected ID",
        )
    return sum(row["peak_bound_micro_usd"] for row in calls)


def summarize(folder):
    """Check raw records locally and return the minimum shareable numerical and hashed fields."""
    report = read(folder / "receipt.json")
    proof = read(folder / "browser.json")
    check(proof == report["verification"], "Local browser evidence changed")
    check(report["counts"] == read(folder / "counts.json"), "Independent counter changed")
    check([d["question"] for d in proof["dialogue"]] == prompts(proof), "Prompts changed")
    check(proof["attachment"] == attachment(), "File mismatch")
    first, second, third = [d["answer"] for d in proof["dialogue"]]
    check(first == second == "OK", "Unexpected prior responses")
    check(
        re.search(rf"A\s*=\s*{proof['corrected']}\b", third, re.I)
        and re.search(rf"B\s*=\s*{proof['b']}\b", third, re.I)
        and str(proof["a"]) not in third
        and "marker.txt" in third.lower()
        and "MAPLE" in third
        and re.search(r"turn\s*2\b", third, re.I)
        and f"replace a with {proof['corrected']}" in third.lower(),
        "Final reply did not identify the correction and file",
    )
    report["verification"] = {
        k: proof[k]
        for k in (
            "a",
            "b",
            "corrected",
            "status",
            "projects",
            "disconnect",
            "wrong_identity_status",
            "automatic_calls",
        )
    } | dict(
        file_digest=proof["attachment"]["sha256"],
        answer_digest=fingerprint(third),
        correction_turn=2,
        answer_checked=True,
    )
    previous = report["counts"]["before"]
    ledger = read(folder / "ledger.json")
    journal = (folder.parent / "dialogue-paid.jsonl").read_text().splitlines()
    entries = [json.loads(line) for line in journal[previous : previous + 5]]
    check(
        all(
            set(item) == {"at", "work", "request", "policy", "provider", "ceiling_micro_usd"}
            for item in entries
        ),
        "Unexpected journal field",
    )
    verify(ledger, entries, proof)
    check(all(report[k] == v for k, v in ledger.items()), "Local accounting evidence changed")
    report["journal"] = entries
    report["expires"] = read(folder.parent / "policy.json")["expires"]
    report["evidence_sha256"] = {
        name: hashlib.sha256((folder / name).read_bytes()).hexdigest()
        for name in ("browser.json", "receipt.json", "ledger.json", "counts.json")
    }
    videos = list((folder / "local-playwright").rglob("*.webm"))
    if videos:
        check(len(videos) == 1 and videos[0].stat().st_size > 10000, "Expected one recording")
        with videos[0].open("rb") as f:
            report["evidence_sha256"]["recording"] = hashlib.file_digest(f, "sha256").hexdigest()
    validate(report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("summaries", type=Path, nargs="+")
    args = parser.parse_args()
    last = None
    works, receipts = set(), set()
    for file in args.summaries:
        row = read(file)
        bound = validate(row)
        if last is not None:
            check(last["counts"]["after"] == row["counts"]["before"], "Counter gap")
            check(row["policy"] == last["policy"], "Policy changed between runs")
        for call in row["calls"]:
            check(call["work"] not in works and call["receipt"] not in receipts, "Reused call")
            works.add(call["work"])
            receipts.add(call["receipt"])
        print(
            f"PASS {row['source']} five requests, cumulative {row['counts']['after']}/12, window ≤ {bound} micro-USD"
        )
        last = row
