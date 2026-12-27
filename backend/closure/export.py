"""Session-scoped, frozen decision exports. No owner text, file paths or raw IDs."""

import hashlib
import os
import platform
import shutil
import tempfile
from collections import defaultdict
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import rfc8785

from .contract import VERSION, check
from .core import OWNER, digest, parse, require, stamp, uid

FILES = ("decisions.jsonl", "candidates.jsonl", "evidence.jsonl")
MAX_BYTES = 256 * 1024 * 1024


def _key(namespace, value):
    if value is None:
        return None
    return namespace + "." + digest([namespace, value])[:32]


def _duration(start, end):
    if not start or not end:
        return None
    return max(0, int((parse(end) - parse(start)).total_seconds() * 1000))


def _proof_row(decision_key, review):
    d = review["data"]
    req = d["request"]
    return {
        "decision_key": decision_key,
        "review_key": _key("review", review["id"]),
        "status": d["status"],
        "reviewer_kind": d["reviewer_kind"],
        "round": review["meta"]["round_no"],
        "criteria_version": req["criteria_version"],
        "input_hash": req["input_manifest_hash"],
        "candidate_hash": req["manifest_hash"],
        "evidence": [
            {
                "key": _key(e["kind"], e["id"]),
                "kind": e["kind"],
                "version": e["version"],
                "sha256": e["sha256"],
            }
            for e in d["evidence"]
        ],
        "checks": [
            {
                "check_key": _key("criterion", item["key"]),
                "evidence_keys": [_key(e["kind"], e["id"]) for e in item["evidence"]],
            }
            for item in d["checks"]
        ],
        "elapsed_ms": _duration(review["created_at"], review["meta"].get("decided_at")),
    }


def _summary(group, decision, run, reviews, mode="simulated"):
    d, meta = decision["data"], decision["meta"]
    did = _key("decision", decision["id"])
    scope = digest(
        {
            "group": group,
            "project": meta["project_id"],
            "task": d["task_id"],
            "revisions": run["meta"].get("revisions", {}) if run else {},
            "policy_version": d["policy_version"],
        }
    )
    candidates = []
    chosen = None
    exclusion_codes = set()
    ranks = meta.get("ranks", [])
    for index, candidate in enumerate(d["candidates"]):
        ident = _key("candidate", [decision["id"], index])
        rank = ranks[index] if index < len(ranks) else None
        matches = candidate == d["chosen"]
        if matches:
            require(not chosen, "EVIDENCE_MISMATCH")
            chosen = ident
        exclusion_codes.update(candidate["exclusion_reasons"])
        candidates.append(
            {
                "decision_key": did,
                "candidate_key": ident,
                "chosen": matches,
                "project_key": _key("project", meta["project_id"]),
                "batch_key": _key("batch", meta["batch_id"]),
                "agent_key": _key("agent", candidate["agent_id"]),
                "runtime_key": _key("runtime", candidate["runtime_id"]),
                "model_key": _key("model", candidate["model_id"]),
                "spec_key": _key("spec", candidate["spec_id"]),
                "snapshot_key": _key("snapshot", candidate["snapshot_id"]),
                "tool_keys": [_key("tool", tool) for tool in candidate["required_tool_ids"]],
                "scope_hash": scope,
                "project_free": meta["project_free"],
                "global_free": meta["global_free"],
                "optional_tools": -rank[0] if rank else None,
                "remaining_slots": -rank[1] if rank else None,
                "model_priority": rank[2] if rank else None,
                "rank": sum(1 for x in ranks if x is not None and x < rank) + 1 if rank else None,
                "execution_ms": (
                    _duration(run["meta"].get("started_at"), run["meta"].get("ended_at"))
                    if run and matches
                    else None
                ),
                "segment_kind": run["data"]["segment_kind"] if run and matches else None,
                **{
                    k: candidate[k]
                    for k in (
                        "exclusion_reasons",
                        "estimate",
                        "priority",
                        "score600",
                        "eligible_wait_seconds",
                        "wait_bonus",
                        "deadline_bonus",
                    )
                },
            }
        )
    require(bool(chosen) == bool(d["chosen"]), "EVIDENCE_MISMATCH")
    if not candidates and d["reason"] in {"NO_CANDIDATE", "CANDIDATE_LIMIT", "DEADLINE_EXPIRED"}:
        exclusion_codes.add(d["reason"])
    require(len(exclusion_codes) <= 200, "INVALID_INPUT")
    ordered = sorted(reviews, key=lambda r: r["meta"]["round_no"])
    proofs = [_proof_row(did, r) for r in ordered]
    review = ordered[-1] if ordered else None
    verdict = review["data"]["status"] if review else None
    ended = review["meta"].get("decided_at") if review else None
    on_time = None
    if verdict == "pass" and ended and meta.get("deadline"):
        on_time = parse(ended) <= parse(meta["deadline"])
    evidence_hashes = sorted({e["sha256"] for e in review["data"]["evidence"]}) if review else []
    row = check(
        "ExportRow",
        {
            "schema_version": "1.1",
            "project_group": group,
            "decision_key": did,
            "task_key": _key("task", d["task_id"]),
            "revision": d["graph_revision"],
            "candidate_keys": [c["candidate_key"] for c in candidates],
            "chosen_key": chosen,
            "exclusions": sorted(exclusion_codes),
            "scope_hash": scope,
            "policy_version": d["policy_version"],
            "mode": mode,
            "usage": run["data"]["usage"] if run else [],
            "queue_ms": _duration(d["created_at"], run["meta"].get("started_at")) if run else None,
            "verification_ms": _duration(run["meta"].get("ended_at"), ended) if run else None,
            "optional_review": False,
            "slots": int(bool(ordered)),
            "outcome": run["data"]["state"] if run else "excluded",
            "verdict": verdict,
            "evidence_hashes": evidence_hashes,
            "on_time": on_time,
            "hidden_pass": None,
        },
    )
    return [row], candidates, proofs


@dataclass(frozen=True)
class View:
    identity: str
    projects: tuple[str, ...]
    group: str
    epoch: int
    instance: str
    cursor: int
    observed_at: datetime
    expires: datetime
    phase: str


def _authorize(tx, projects, view=None):
    actor = tx.actor
    require(
        actor["role"] == "O" and actor["id"] == OWNER and actor.get("_hash") and actor.get("session_id"),
        "SCOPE_DENIED",
    )
    require(tx.system["data"]["phase"] in {"M1", "M2", "M3"}, "FEATURE_DISABLED")
    for project in projects:
        tx.get("projects", project)
    if view:
        require(
            tx.system["meta"]["auth_epoch"] == view.epoch
            and tx.system["meta"]["instance_epoch"] == view.instance,
            "SCOPE_DENIED",
        )
        require(tx.now < view.expires and view.cursor <= tx.seq, "CURSOR_EXPIRED")
        tx.guard(lambda: require(tx.now < view.expires, "CURSOR_EXPIRED"))


def _freeze(tx, projects, as_of_cursor, mode):
    require(mode == "simulated" or tx.system["data"]["phase"] in ("M2", "M3"), "FEATURE_DISABLED")
    _authorize(tx, projects)
    if as_of_cursor is not None:
        require(tx.seq == as_of_cursor, "STALE_VERSION")
    meta = tx.system["meta"]
    view = View(
        uid(),
        projects,
        _key("group", projects),
        meta["auth_epoch"],
        meta["instance_epoch"],
        tx.seq,
        tx.now,
        tx.now + timedelta(seconds=tx.settings.view_seconds),
        tx.system["data"]["phase"],
    )
    runs = {r["data"]["decision_id"]: r for r in tx.all("runs") if tx.project(r) in projects}
    reviews = defaultdict(list)
    for review in tx.all("reviews"):
        reviews[review["data"]["request"]["target_run_id"]].append(review)
    history = []
    for decision in tx.all("decisions"):
        if tx.project(decision) not in projects:
            continue
        run = runs.get(decision["id"])
        if run:
            runtime = tx.get("capabilities", run["data"]["runtime_id"])
            if runtime["data"]["mode"] != mode:
                continue
        elif mode == "live":
            continue
        history.append(_summary(view.group, decision, run, reviews[run["id"]] if run else [], mode))
    return view, history


def write(
    kernel,
    actor,
    project_id,
    destination: Path,
    *,
    batch_size=100,
    mode="simulated",
    as_of_cursor=None,
    validate_view=None,
) -> Path:
    """Create a new private directory only after every page passes reauthorization.

    The Kernel freezes a typed, text-free view at one cursor. JSON and filesystem work is outside
    the transaction. A session or scope change aborts even if all row bytes have been staged.
    """
    require(mode in {"simulated", "live"}, "FEATURE_DISABLED")
    require(isinstance(batch_size, int) and 1 <= batch_size <= 200, "INVALID_INPUT")
    scope = [project_id] if isinstance(project_id, str) else project_id
    require(isinstance(scope, (list, tuple)) and scope and all(isinstance(p, str) and p for p in scope))
    projects = tuple(sorted(set(scope)))
    destination = Path(destination)
    require(not os.path.lexists(destination), "INVALID_INPUT", "导出目录已存在")
    view, history = kernel.atomic(lambda tx: _freeze(tx, projects, as_of_cursor, mode), actor)

    def verify(tx):
        _authorize(tx, projects, view)
        if validate_view:
            validate_view(tx)

    def check_view():
        kernel.atomic(verify, actor)

    destination.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=".export-", dir=destination.parent))
    try:
        digests = {name: hashlib.sha256() for name in FILES}
        totals = {name: 0 for name in FILES}
        size = 0
        with ExitStack() as stack:
            streams = {name: stack.enter_context((tmp / name).open("xb")) for name in FILES}
            for offset in range(0, len(history), batch_size):
                check_view()
                for record in history[offset : offset + batch_size]:
                    for name, records in zip(FILES, record, strict=True):
                        for row in records:
                            raw = rfc8785.dumps(row) + b"\n"
                            size += len(raw)
                            require(size <= MAX_BYTES, "INVALID_INPUT", "导出超限，请缩小范围")
                            digests[name].update(raw)
                            streams[name].write(raw)
                            totals[name] += 1
                if hook := kernel.settings.hooks.get("export_batch"):
                    hook()
            for stream in streams.values():
                stream.flush()
                os.fsync(stream.fileno())
        manifest = {
            "schema_version": "1.1",
            "contract_version": VERSION,
            "project_group": view.group,
            "mode": mode,
            "as_of_cursor": view.cursor,
            "as_of": stamp(view.observed_at),
            "view_key": _key("view", view.identity),
            "missing": "null",
            "environment": {
                "python": platform.python_version(),
                "os": platform.system(),
                "phase": view.phase,
            },
            "files": {
                name: {"sha256": digests[name].hexdigest(), "rows": totals[name]} for name in FILES
            },
        }
        with (tmp / "manifest.json").open("xb") as stream:
            stream.write(rfc8785.dumps(manifest) + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        check_view()
        require(not os.path.lexists(destination), "INVALID_INPUT", "导出目录已存在")
        tmp.rename(destination)
        return destination
    finally:
        if tmp.exists():
            shutil.rmtree(tmp)
