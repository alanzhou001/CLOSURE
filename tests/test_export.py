"""A paired owner can export a fixed, deidentified view. Revocation aborts publication."""

import hashlib
import json
from datetime import timedelta

import pytest
from closure import export, verification
from closure.contract import check
from closure.core import DomainError

from tests.support import task, world
from tests.test_domain_transactions import deliver


def owner(kernel):
    token = kernel.pair(kernel.pairing())
    return token, kernel.authenticate(token)


def lines(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def test_t15_export_reconstruct_and_redact(kernel, tmp_path):
    w = world(kernel)
    secret = "Private text /Users/example/secret"
    w.graph([task("alpha", objective=secret), task("beta")], [("alpha", "beta")])
    delivered = deliver(kernel, w, secret.encode(), "text/plain")
    assert kernel.atomic(verification.autocheck) == 1
    assert len(w.schedule()) == 1
    token, actor = owner(kernel)
    destination = tmp_path / "first"
    before = len(kernel.events())
    assert export.write(kernel, actor, w.project, destination, batch_size=1) == destination
    assert len(kernel.events()) == before
    manifest = json.loads((destination / "manifest.json").read_text())
    assert manifest["as_of_cursor"] == before
    assert manifest["mode"] == "simulated"
    assert set(manifest["files"]) == {"decisions.jsonl", "candidates.jsonl", "evidence.jsonl"}
    for name, facts in manifest["files"].items():
        assert hashlib.sha256((destination / name).read_bytes()).hexdigest() == facts["sha256"]
        assert len(lines(destination / name)) == facts["rows"]
    raw = b"".join(file.read_bytes() for file in destination.iterdir())
    for text in [
        secret,
        token,
        actor["session_id"],
        actor["_hash"],
        w.project,
        w.worker_token,
        w.agent,
        str(kernel.settings.files),
        delivered["id"],
    ]:
        assert text.encode() not in raw
    records = lines(destination / "decisions.jsonl")
    details = lines(destination / "candidates.jsonl")
    proofs = lines(destination / "evidence.jsonl")
    for row in records:
        check("ExportRow", row)
        assert row["hidden_pass"] is None
        candidates = [d for d in details if d["decision_key"] == row["decision_key"]]
        assert sorted(c["candidate_key"] for c in candidates) == sorted(row["candidate_keys"])
        assert [c["candidate_key"] for c in candidates if c["chosen"]] == [row["chosen_key"]]
    keys = {row["decision_key"] for row in records}
    assert len(keys) == 2
    assert all(d["decision_key"] in keys for d in details + proofs)
    [done] = [row for row in records if row["verdict"] == "pass"]
    [queued] = [row for row in records if row["outcome"] == "queued"]
    assert done["queue_ms"] >= 0 and done["verification_ms"] >= 0
    assert done["usage"] == [{"unit": "calls", "amount": 1}]
    assert queued["queue_ms"] is None and queued["verification_ms"] is None
    assert proofs[0]["decision_key"] == done["decision_key"]
    assert sorted({e["sha256"] for e in proofs[0]["evidence"]}) == sorted(done["evidence_hashes"])
    with pytest.raises(DomainError):
        export.write(kernel, actor, w.project, destination)
    assert raw == b"".join(file.read_bytes() for file in destination.iterdir())


@pytest.mark.parametrize("change", ["revoke", "expire", "deny"])
def test_t15_export_aborts_midstream_and_never_publishes_partial_directory(kernel, tmp_path, change):
    w = world(kernel)
    w.graph([task("a"), task("b")])
    assert len(w.schedule()) == 2
    _, actor = owner(kernel)
    dest = tmp_path / "do-not-publish"

    def invalidate():
        assert not dest.exists()
        if change == "revoke":
            kernel.revoke_session(actor["session_id"])
        elif change == "expire":
            expired = kernel.settings.clock() + timedelta(minutes=60)
            kernel.settings.clock = lambda: expired
        else:
            grant = kernel.rows("grants")[0]
            kernel.command(
                "grant.configure",
                {"action": "revoke", "grant_id": grant["id"], "reason": "export revoked"},
                grant["version"],
            )

    kernel.settings.hooks["export_batch"] = invalidate
    with pytest.raises(DomainError):
        export.write(kernel, actor, w.project, dest, batch_size=1)
    assert not dest.exists()
    assert not list(tmp_path.glob(".export-*"))
    del kernel.settings.hooks["export_batch"]
    _, replacement = owner(kernel)
    export.write(kernel, replacement, w.project, dest)
    assert len(lines(dest / "decisions.jsonl")) == 2


def test_t15_export_only_accepts_paired_owner_and_current_scope(kernel, tmp_path):
    w = world(kernel)
    _, actor = owner(kernel)
    dest = tmp_path / "not-authorized"
    for incoming, project, mode in [
        (kernel.owner, w.project, "simulated"),
        (w.w, w.project, "simulated"),
        (actor, [], "simulated"),
        (actor, [w.project, w.agent], "simulated"),
        (actor, w.project, "live"),
    ]:
        with pytest.raises(DomainError):
            export.write(kernel, incoming, project, dest, mode=mode)
        assert not dest.exists()
