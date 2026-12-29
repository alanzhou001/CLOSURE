"""Independent, version-bound deterministic verification and owner review."""

import csv
import io
import json
import re
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from . import goals, knowledge
from .core import OWNER, DomainError, Tx, digest, parse, require, stamp, uid

VERIFIER = "00000000-0000-4000-8000-000000000004"
CALCULATION = frozenset({"计算正确", "计算和证据一致", "输出 n、sum、mean 并提供输入引用", "calculation"})
DETAILED_REPORT = "报告列出样本数、总和与均值"
TRACEABILITY = frozenset({"报告可追溯", "正文均值对应 A 的版本", "traceability", DETAILED_REPORT})
SOURCE_CHECKS = CALCULATION | TRACEABILITY
CANDIDATE_FIELDS = (
    "task_id",
    "target_run_id",
    "graph_revision",
    "snapshot_id",
    "criteria_version",
    "policy_version",
    "input_manifest_hash",
    "required_checks",
    "evidence",
)
SUBJECT = ("review_id", "task_id", "target_run_id", "snapshot_id", "criteria_version", "manifest_hash")


def candidate_hash(req):
    return digest({k: req[k] for k in CANDIDATE_FIELDS})


def _unique(pairs):
    if len({k for k, v in pairs}) != len(pairs):
        raise ValueError("duplicate field")
    return dict(pairs)


def _stats(raw):
    data = json.loads(raw.decode(), object_pairs_hook=_unique, parse_float=Decimal)
    if not (
        isinstance(data, dict)
        and set(data) == {"n", "sum", "mean"}
        and type(data["n"]) is int
        and data["n"] > 0
        and type(data["sum"]) is int
        and type(data["mean"]) in (int, Decimal)
    ):
        raise ValueError("incomplete calculation")
    return data


def _values(source):
    rows = list(csv.reader(io.StringIO(source.decode(), newline=""), strict=True))
    if not rows or rows[0] != ["x"] or len(rows) == 1:
        raise ValueError("expected a nonempty one-column CSV headed x")
    if any(len(row) != 1 or not re.fullmatch(r"[+-]?[0-9]{1,18}", row[0]) for row in rows[1:]):
        raise ValueError("invalid integer")
    return [int(row[0]) for row in rows[1:]]


def check_calculation(source: bytes, computed: bytes) -> bool:
    try:
        values = _values(source)
        target = {
            "n": len(values),
            "sum": sum(values),
            "mean": (Decimal(sum(values)) / len(values)).quantize(Decimal("0.1")),
        }
        return _stats(computed) == target
    except (ValueError, InvalidOperation, csv.Error, RecursionError):
        return False


def check_report(computed: bytes, report: bytes, *, include_sum=False) -> bool:
    """Derive the required format from the approved criteria, never the submitted bytes."""
    try:
        values = _stats(computed)
        mean = (Decimal(values["sum"]) / values["n"]).quantize(Decimal("0.1"))
        total = f", sum={values['sum']}" if include_sum else ""
        return values["mean"] == mean and report == f"n={values['n']}{total}, mean={mean:.1f}\n".encode()
    except (ValueError, InvalidOperation, RecursionError):
        return False


def valid_checks(request, submission, reports=None):
    """Validate exact coverage and the set equality of flattened evidence, including hashes."""
    reports = reports or {}
    allowed = {knowledge.key(r): r for r in request["evidence"]}
    expected = {c["key"] for c in request["required_checks"]}
    actual = set()
    union = {}
    for check in submission["checks"]:
        key = check["key"]
        if key not in expected or key in actual or not check["evidence"]:
            return False
        actual.add(key)
        local = set()
        for evidence in check["evidence"]:
            ident = knowledge.key(evidence)
            if ident in local or (allowed.get(ident) != evidence and reports.get(key) != evidence):
                return False
            local.add(ident)
            union[ident] = evidence
    if len(union) != len(submission["evidence"]) or any(
        union.get(knowledge.key(e)) != e for e in submission["evidence"]
    ):
        return False
    if len(set(map(knowledge.key, submission["evidence"]))) != len(union):
        return False
    return {"pass": actual == expected and bool(actual), "fail": bool(actual), "abstain": True}.get(
        submission["verdict"], False
    )


def _policy(tx, run):
    cap = tx.get("capabilities", run["meta"]["binding"]["policy_id"])
    return cap["meta"]["config_ref"] if cap["data"]["enabled"] else None


def independent(tx, run, reviewer_id):
    """Exclude author and related agent identities even if an internal caller proposes one."""
    authors = {run["data"]["agent_id"]}
    for output in run["data"]["result_refs"]:
        if output["kind"] == "knowledge_version":
            authors.add(tx.get("knowledge_versions", output["id"])["data"]["author_id"])

    def chain(ident):
        seen = set()
        while ident and ident not in seen:
            seen.add(ident)
            agent = tx.find("agents", ident)
            ident = agent and agent["data"]["parent_id"]
        return seen

    def affiliations(ident):
        related = chain(ident)
        for actor in list(related):
            agent = tx.find("agents", actor)
            seat = tx.find("participations", agent["meta"].get("seat_id", actor) if agent else actor)
            if seat:
                related.add(seat["data"]["identity_id"])
        return related

    reviewers = affiliations(reviewer_id)
    return not any(reviewers.intersection(affiliations(a)) for a in authors)


def _assign(tx, job, *, human=False):
    frozen = job["data"]["request"]
    run = tx.get("runs", frozen["target_run_id"])
    task = tx.get("tasks", frozen["task_id"])
    policy = _policy(tx, run)
    human = human or policy == "human.review"
    reviewer = OWNER if human else VERIFIER
    if policy not in ("human.review", "deterministic.review") or not independent(tx, run, reviewer):
        goals._state(tx, task, "blocked", "NO_INDEPENDENT_REVIEWER")
        tx.touch(job)["data"]["state"] = "waiting"
        return None
    if task["data"]["state"] == "blocked":
        require(task["data"]["blocked_reason"] == "NO_INDEPENDENT_REVIEWER", "INVALID_TRANSITION")
        goals._state(tx, task, "pending")
    if task["data"]["state"] != "verifying":
        goals._state(tx, task, "verifying")
    rid = uid()
    request = deepcopy(frozen) | {"review_id": rid, "reviewer_id": reviewer, "version": 1}
    tx.touch(job)["data"]["round"] += 1
    job["data"].update(state="assigned", review_id=rid)
    return tx.add(
        "reviews",
        {
            "request": request,
            "status": "pending",
            "reviewer_kind": "human" if human else "deterministic",
            "checks": [],
            "evidence": [],
            "reason": None,
        },
        {
            "job_id": job["id"],
            "project_id": tx.project(task),
            "round_no": job["data"]["round"],
            "execution_epoch": tx.system["data"]["execution_epoch"],
            "expires_at": stamp(tx.now + timedelta(seconds=tx.settings.approval_seconds)),
        },
        id=rid,
    )


def finish(tx: Tx, run: dict):
    data = run["data"]
    require(data["state"] == "succeeded" and data["segment_kind"] != "dispatch", "INVALID_TRANSITION")
    task = tx.get("tasks", data["task_id"])
    require(task["data"]["state"] == "running", "INVALID_TRANSITION")
    snap = tx.get("snapshots", data["snapshot_id"])
    require(knowledge.fresh(tx, snap) and goals.eligible(tx, task), "SNAPSHOT_STALE")
    knowledge.guard_snapshot(tx, snap)
    manifest = snap["data"]
    mission = tx.ancestors(tx.project(task))[1]["data"]
    graph = tx.get("graphs", tx.project(task))["data"]
    targets = goals._checks(goals._mappings(graph), task["id"])
    criteria = {c["key"]: c for c in mission["acceptance"]}
    checks = [{"key": f"local.{n}", "text": t} for n, t in enumerate(task["data"]["criteria"], 1)]
    checks.extend(criteria[k] for k in targets)
    outputs = data["result_refs"]
    require(0 < len(outputs) == len(set(map(knowledge.key, outputs))), "EVIDENCE_MISMATCH")
    for material in outputs:
        row = tx.get(knowledge.MATERIALS[material["kind"]], material["id"])
        info = row["data"]
        require(
            (info.get("run_id") or info.get("author_run_id")) == run["id"]
            and tx.project(row) == tx.project(task),
            "EVIDENCE_MISMATCH",
        )
    evidence = [*manifest["input_evidence"], *(knowledge.evidence(tx, r) for r in outputs)]
    for action in run["meta"].get("actions", []):
        if action.get("receipt"):
            evidence.append(action["receipt"])
    # A human reviewer can inspect the original source of a verified predecessor.
    # The execution itself sees only that predecessor's output.
    for previous in goals.predecessors(tx, task):
        old = tx.get("reviews", previous["meta"]["review_id"])["data"]["request"]
        evidence.extend(old["evidence"])
    evidence = sorted({knowledge.key(ev): ev for ev in evidence}.values(), key=knowledge.key)
    require(len(evidence) <= 200, "EVIDENCE_MISMATCH", "验收资料超过上限")
    req = {
        "task_id": task["id"],
        "target_run_id": run["id"],
        "snapshot_id": snap["id"],
        "criteria_version": manifest["criteria_version"],
        "policy_version": manifest["policy_version"],
        "input_manifest_hash": manifest["manifest_hash"],
        "graph_revision": manifest["graph_revision"],
        "criteria": [c["text"] for c in checks],
        "required_checks": checks,
        "evidence": evidence,
    }
    req["manifest_hash"] = candidate_hash(req)
    job = tx.add(
        "_verification_jobs",
        {"request": deepcopy(req), "state": "waiting", "round": 0, "project_id": tx.project(task)},
    )
    task["meta"]["verification_job_id"] = job["id"]
    return _assign(tx, job)


def invalidate(tx, task, reason):
    ident = task["meta"].pop("verification_job_id", None)
    if ident:
        tx.private(task)
        job = tx.get("_verification_jobs", ident)
        tx.touch(job)["data"].update(state="invalid", reason=reason)
        if job["data"].get("review_id"):
            review = tx.get("reviews", job["data"]["review_id"])
            if review["data"]["status"] == "pending":
                tx.touch(review)["data"].update(status="superseded", reason=reason)


def _current(tx, review):
    req = review["data"]["request"]
    run = tx.get("runs", req["target_run_id"])
    task = tx.get("tasks", req["task_id"])
    job = tx.get("_verification_jobs", review["meta"]["job_id"])
    snap = tx.get("snapshots", req["snapshot_id"])
    expires = parse(review["meta"]["expires_at"])
    require(not tx.system["data"]["paused"], "PAUSED")
    require(
        review["data"]["status"] == "pending"
        and task["data"]["state"] == "verifying"
        and job["data"].get("review_id") == review["id"]
        and job["data"]["state"] == "assigned"
        and review["meta"]["execution_epoch"] == tx.system["data"]["execution_epoch"]
        and expires > tx.now,
        "STALE_VERSION",
    )
    require(
        run["data"]["state"] == "succeeded"
        and run["data"]["snapshot_id"] == snap["id"]
        and req["input_manifest_hash"] == snap["data"]["manifest_hash"]
        and req["graph_revision"] == snap["data"]["graph_revision"]
        and req["criteria_version"] == task["data"]["criteria_version"]
        and req["manifest_hash"] == candidate_hash(req) == job["data"]["request"]["manifest_hash"]
        and knowledge.fresh(tx, snap)
        and goals.eligible(tx, task),
        "SNAPSHOT_STALE",
    )
    require(independent(tx, run, req["reviewer_id"]), "REVIEW_CONFLICT")
    knowledge.guard_snapshot(tx, snap)
    tx.guard(lambda: require(expires > tx.now, "STALE_VERSION"))
    return job, task, run


def readable(tx, review):
    req = review["data"]["request"]
    actor = tx.actor
    require(
        (
            actor["role"] == "O"
            and review["data"]["reviewer_kind"] == "human"
            and actor["id"] == req["reviewer_id"]
        )
        or (
            actor["role"] == "E"
            and actor.get("review_id") == review["id"]
            and actor["id"] == req["reviewer_id"]
        ),
        "REVIEW_CONFLICT",
    )
    _current(tx, review)
    return req["evidence"] + list(review["meta"].get("reports", {}).values())


def evidence_ticket(tx: Tx, review_id: str) -> str:
    """Only the trusted verifier dispatcher can mint an E ticket. It never authorizes submit."""
    require(tx.actor["role"] == "K", "SCOPE_DENIED")
    review = tx.get("reviews", review_id)
    require(review["data"]["reviewer_kind"] == "deterministic", "SCOPE_DENIED")
    _current(tx, review)
    expiry = min(
        parse(review["meta"]["expires_at"]), tx.now + timedelta(seconds=tx.settings.token_seconds)
    )
    return tx.issue("E", VERIFIER, expiry, review_id=review_id)


def _outcome(tx, request, run):
    if run["meta"].get("mode") == "managed":
        from .crosscheck import checks

        return checks(tx, request, run)
    """Return only conclusions supported by the installed rule set."""
    outputs = run["data"]["result_refs"]
    raw = [knowledge.raw_bytes(tx, r) for r in outputs]
    task = tx.get("tasks", request["task_id"])
    # Keep prior batches in the review manifest, but verify this calculation and its
    # dependent report against the immutable input of this approved addition only.
    source = task["meta"].get("commission_source")
    csv_sources = []
    for ev in request["evidence"]:
        if source and knowledge.key(ev) != knowledge.key(source):
            continue
        if ev["kind"] == "artifact":
            file = tx.get("artifacts", ev["id"])["data"]
            if file["mime"] == "text/csv" and not file["run_id"]:
                csv_sources.append(knowledge.raw_bytes(tx, ev))
    if source:
        require(len(csv_sources) == 1, "EVIDENCE_MISMATCH")
    prior = [
        tx.get("runs", p["meta"]["accepted_run_id"])["data"]["result_refs"]
        for p in goals.predecessors(tx, task)
    ]
    checks = {}
    for check in request["required_checks"]:
        text = check["text"].strip()
        k = check["key"]
        result = None
        if text == "文本计数正确":
            if len(task["data"]["required_inputs"]) == 1 and len(raw) == 1:
                from hashlib import sha256

                reference = task["data"]["required_inputs"][0]
                try:
                    source = knowledge.raw_bytes(tx, reference)
                    content = source.decode("utf-8")
                    output = json.loads(raw[0], object_pairs_hook=_unique)
                    result = (
                        isinstance(output, dict)
                        and type(output.get("lines")) is int
                        and type(output.get("characters")) is int
                        and output
                        == dict(
                            characters=sum(1 for _ in content),
                            lines=len(content.splitlines()),
                            sha256=sha256(source).hexdigest(),
                        )
                    )
                except (ValueError, RecursionError):
                    result = False
        elif text == "artifact.nonempty":
            result = all(raw) and all(e["kind"] == "artifact" for e in outputs)
        elif text in CALCULATION:
            if len(csv_sources) == 1:
                result = len(raw) == 1 and check_calculation(csv_sources[0], raw[0])
        elif text in TRACEABILITY and len(prior) == 1 and len(prior[0]) == 1:
            computed = knowledge.raw_bytes(tx, prior[0][0])
            result = len(raw) == 1 and check_report(
                computed, raw[0], include_sum=DETAILED_REPORT in request["criteria"]
            )
            if csv_sources:
                result = result and len(csv_sources) == 1 and check_calculation(csv_sources[0], computed)
        checks[k] = result
    return checks


def command(tx: Tx, name: str, p: dict, expected: int | None):
    require(name == "review.submit")
    review = tx.get("reviews", p["review_id"])
    data = review["data"]
    req = data["request"]
    actor = tx.actor
    role = "O" if data["reviewer_kind"] == "human" else "V"
    require(actor["role"] == role and actor["id"] == req["reviewer_id"], "REVIEW_CONFLICT")
    tx.check_version(review, expected)
    job, task, run = _current(tx, review)
    require(all(req[k] == p[k] for k in SUBJECT), "EVIDENCE_MISMATCH")
    verdict = p["verdict"]
    require(valid_checks(req, p, review["meta"].get("reports")), "EVIDENCE_MISMATCH")
    outputs = set(map(knowledge.key, run["data"]["result_refs"]))
    required = {c["key"]: c["text"].strip() for c in req["required_checks"]}
    material = {knowledge.key(e) for e in req["evidence"] if e["kind"] in knowledge.MATERIALS}
    for ev in [*req["evidence"], *p["evidence"]]:
        knowledge.raw_bytes(tx, ev)
    for check in p["checks"]:
        identifiers = set(map(knowledge.key, check["evidence"]))
        require(outputs <= identifiers, "EVIDENCE_MISMATCH", "证据必须指向本次被审产物")
        if required[check["key"]] in SOURCE_CHECKS:
            require(material <= identifiers, "EVIDENCE_MISMATCH", "缺少输入或前驱证据")
    outcomes = _outcome(tx, req, run)
    if verdict == "pass":
        for key, actual in outcomes.items():
            human_only = role == "O" and required[key] not in SOURCE_CHECKS
            require(actual is True or (human_only and actual is None), "EVIDENCE_MISMATCH")
        require(
            not any(
                tx.project(r) == tx.project(task) and r["data"]["unresolved"]
                for r in tx.all("reconciliations")
            ),
            "EFFECT_UNKNOWN",
        )
    elif verdict == "fail":
        for check in p["checks"]:
            key = check["key"]
            human_only = role == "O" and required[key] not in SOURCE_CHECKS
            require(outcomes[key] is False or (human_only and outcomes[key] is None), "EVIDENCE_MISMATCH")
    tx.touch(review)["data"].update(
        status=verdict, reason=p["reason"], checks=p["checks"], evidence=p["evidence"]
    )
    review["meta"]["decided_at"] = stamp(tx.now)
    tx.touch(job)["data"]["state"] = verdict
    tx.touch(task)["meta"].pop("verification_job_id", None)
    if verdict == "pass":
        proofs = {}
        for check in p["checks"]:
            if check["key"].startswith("local."):
                continue
            row = tx.add(
                "_proofs",
                {
                    "review_id": review["id"],
                    "project_id": tx.project(task),
                    "task_id": task["id"],
                    "graph_revision": req["graph_revision"],
                    "criteria_version": req["criteria_version"],
                    "criterion_key": check["key"],
                    "source_proof_id": None,
                    "evidence": check["evidence"],
                    "invalidated_at": None,
                },
            )
            proofs[check["key"]] = row["id"]
        task["meta"].update(
            review_id=review["id"],
            accepted_revision=req["graph_revision"],
            accepted_run_id=run["id"],
            proofs=proofs,
        )
        goals._state(tx, task, "succeeded")
    elif verdict == "fail":
        retry = task["data"]["execution_rounds"] < min(
            task["meta"]["max_attempts"], run["meta"]["limits"]["max_attempts"]
        )
        if any(
            d["data"]["run_id"] == run["id"] and d["data"]["state"] == "unknown"
            for d in tx.all("reservations")
        ):
            goals._state(tx, task, "blocked", "COST_UNKNOWN")
        else:
            goals._state(tx, task, "ready" if retry else "failed")
    elif role == "V":
        task["meta"]["verification_job_id"] = job["id"]
        _assign(tx, job, human=True)
    else:
        goals._state(tx, task, "blocked", "ABSTAINED")
    if task["meta"].get("work_id"):
        from .handback import checked

        checked(tx, task, review, verdict)
    goals.refresh(tx, tx.project(task))
    return review


def _act(tx, name, p, expected):
    previous = tx.actor
    try:
        tx.actor = {"role": "V", "id": VERIFIER}
        return (knowledge.command if name == "knowledge.review" else command)(tx, name, p, expected)
    finally:
        tx.actor = previous


def _review_sources(tx, project_id):
    changed = 0
    for v in tx.all("knowledge_versions"):
        d = v["data"]
        if d["status"] != "proposed" or d["author_id"] != OWNER:
            continue
        item = tx.get("knowledge", d["item_id"])
        project = tx.project(item)
        if (project_id and project_id != project) or not tx.scope_active(project):
            continue
        if item["data"]["accepted_revision"] != d["base_revision"]:
            continue
        if len(d["provenance"]) != 1 or d["provenance"][0]["kind"] != "artifact":
            continue
        file = d["provenance"][0]
        if tx.get("artifacts", file["id"])["data"]["mime"] != "text/csv":
            continue
        policies = [
            tx.get("agent_specs", agent["data"]["current_spec_id"])["data"]["spec"]["policy_id"]
            for agent in tx.all("agents")
            if agent["data"]["home_project_id"] == project and agent["data"]["state"] == "ready"
        ]
        if not any(
            tx.get("capabilities", pid)["meta"]["config_ref"] == "deterministic.review"
            and tx.get("capabilities", pid)["data"]["enabled"]
            for pid in policies
        ):
            continue
        try:
            raw = knowledge.raw_bytes(tx, file)
            correct = bool(_values(raw)) and raw == d["body"].encode()
        except (DomainError, ValueError, csv.Error):
            correct = False
        _act(
            tx,
            "knowledge.review",
            {
                "version_id": v["id"],
                "verdict": "accepted" if correct else "rejected",
                "reason": "CSV 正文及原始文件一致" if correct else "CSV 格式或来源不符",
            },
            item["version"],
        )
        changed += 1
    return changed


def _judge(tx, review):
    req = review["data"]["request"]
    _, _, run = _current(tx, review)
    results = _outcome(tx, req, run)
    failed = {k for k, v in results.items() if v is False}
    verdict = "fail" if failed else "abstain" if None in results.values() else "pass"
    checks = []
    union = {}
    for key, result in results.items():
        if result is None or (failed and key not in failed):
            continue
        payload = {
            "review_id": review["id"],
            "criterion_key": key,
            "rule_revision": req["policy_version"],
            "manifest_hash": req["manifest_hash"],
            "outcome": result,
        }
        items = list(req["evidence"])
        if len(items) + len(results) <= 200:
            row = tx.add(
                "_check_reports",
                {"project_id": tx.project(review), "payload": payload, "sha256": digest(payload)},
            )
            proof = {
                "kind": "check_report",
                "id": row["id"],
                "version": 1,
                "sha256": row["data"]["sha256"],
            }
            review["meta"].setdefault("reports", {})[key] = proof
            items.append(proof)
        checks.append({"key": key, "evidence": items})
        union.update({knowledge.key(i): i for i in items})
    reasons = {
        "fail": "交付与独立计算或证据规则不符",
        "pass": "逐项核验通过",
        "abstain": "检查器无法判断全部条目，转人工复核",
    }
    body = {k: req[k] for k in SUBJECT}
    _act(
        tx,
        "review.submit",
        body
        | {
            "verdict": verdict,
            "checks": checks,
            "evidence": sorted(union.values(), key=knowledge.key),
            "reason": reasons[verdict],
        },
        review["version"],
    )


def autocheck(tx: Tx, project_id=None) -> int:
    require(tx.actor["role"] == "K", "SCOPE_DENIED")
    if tx.system["data"]["paused"]:
        return 0
    changed = _review_sources(tx, project_id)
    from .dispatch import review_order

    available = tx.settings.verification_slots
    for job in review_order(tx,tx.all("_verification_jobs")):
        d = job["data"]
        if (project_id and d["project_id"] != project_id) or d["state"] not in ("waiting", "assigned"):
            continue
        if not tx.scope_active(d["project_id"]):
            continue
        task = tx.get("tasks", d["request"]["task_id"])
        snap = tx.get("snapshots", d["request"]["snapshot_id"])
        usable = knowledge.fresh(tx, snap) and goals.eligible(tx, task)
        if usable:
            try:
                for ev in d["request"]["evidence"]:
                    knowledge.raw_bytes(tx, ev)
            except DomainError:
                usable = False
        if not usable:
            goals._stop(tx, task, "SNAPSHOT_STALE", stale=True)
            goals.refresh(tx, d["project_id"])
            changed += 1
            continue
        if d["state"] == "waiting":
            if task["meta"].get("work_id") and available <= 0:
                continue
            if d["round"] >= 3:
                continue
            review = _assign(tx, job)
        else:
            review = tx.get("reviews", d["review_id"])
            if (
                review["data"]["status"] != "pending"
                or parse(review["meta"]["expires_at"]) <= tx.now
                or review["meta"]["execution_epoch"] != tx.system["data"]["execution_epoch"]
            ):
                if review["data"]["status"] == "pending":
                    tx.touch(review)["data"].update(status="superseded", reason="指派已过期")
                if d["round"] >= 3:
                    tx.touch(job)["data"]["state"] = "waiting"
                    goals._state(tx, task, "blocked", "NO_INDEPENDENT_REVIEWER")
                    continue
                review = _assign(tx, job, human=review["data"]["reviewer_kind"] == "human")
        if review and review["data"]["reviewer_kind"] == "deterministic":
            if task["meta"].get("work_id"):
                if available <= 0:
                    continue
                available -= 1
            _judge(tx, review)
            changed += 1
    return changed
