"""Immutable local files, knowledge approvals, pinned cross-project grants and Run inputs."""

import base64
import binascii
import hashlib
import json
import os
import re
import stat
import tempfile
from copy import deepcopy
from pathlib import Path

import rfc8785

from .core import GLOBAL, DomainError, Tx, digest, fail, parse, ref, require, stamp, uid

MAX_BYTES = 1024 * 1024
TEXT_TYPES = {"text/csv", "text/plain", "text/markdown", "application/json", "text/tab-separated-values"}
MATERIALS = {"artifact": "artifacts", "knowledge_version": "knowledge_versions"}
EVIDENCE = {**MATERIALS, "receipt": "_receipts", "check_report": "_check_reports"}


def _sha(raw: bytes):
    return hashlib.sha256(raw).hexdigest()


def read_file(root: Path, key: str) -> bytes:
    if not re.fullmatch("[0-9a-f]{64}", key):
        raise ValueError("invalid file key")
    try:
        with os.fdopen(os.open(root / key, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise ValueError("not a regular file")
            raw = f.read(MAX_BYTES + 1)
    except OSError as error:
        raise ValueError("unavailable file") from error
    if len(raw) > MAX_BYTES or _sha(raw) != key:
        raise ValueError("content mismatch")
    return raw


def _decode(p: dict) -> bytes:
    encoded = p["data_base64"]
    if not encoded or len(encoded) > ((MAX_BYTES + 2) // 3) * 4:
        raise ValueError("invalid artifact size")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as error:
        raise ValueError("invalid base64") from error
    if not raw or len(raw) > MAX_BYTES or base64.b64encode(raw).decode() != encoded:
        raise ValueError("noncanonical encoding or invalid size")
    mime = p["mime"].lower()
    if mime in TEXT_TYPES:
        text = raw.decode("utf-8")
        if "\x00" in text:
            raise ValueError("invalid text")
        if mime == "application/json":
            try:
                json.loads(text)
            except (ValueError, RecursionError) as error:
                raise ValueError("invalid JSON") from error
    elif mime != "application/octet-stream":
        raise ValueError("unregistered file type")
    return raw


def stage_file(root: Path, p: dict) -> str:
    """Never overwrite a previous blob, including corrupt ones. Recovery audits orphans separately."""
    raw = _decode(p)
    key = _sha(raw)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink():
        raise ValueError("unsafe file root")
    with tempfile.NamedTemporaryFile(dir=root, prefix=".staging-", delete=False) as f:
        try:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
            try:
                os.link(f.name, root / key)
            except FileExistsError:
                if read_file(root, key) != raw:
                    raise ValueError("corrupt blob")
        finally:
            os.unlink(f.name)
    descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    return key


def upload(tx: Tx, p: dict, run=None):
    if run is None:
        require(tx.actor["role"] == "O", "SCOPE_DENIED")
        project_id = p["project_id"]
        require(bool(p["source"].strip()))
        provenance = []
    else:
        from . import execution

        execution.validate(tx, run)
        rd = run["data"]
        require(
            tx.actor.get("run_id") == p["run_id"] == run["id"] and rd["fence"] == p["fence"], "LEASE_LOST"
        )
        require(rd["segment_kind"] != "dispatch" and "artifact.upload" in tx.actions(run), "SCOPE_DENIED")
        project_id = tx.get("tasks", rd["task_id"])["data"]["project_id"]
        provenance = deepcopy(tx.get("snapshots", rd["snapshot_id"])["data"]["refs"])
    tx.get("projects", project_id)
    require(tx.scope_active(project_id), "SCOPE_DENIED")
    require(not tx.system["data"]["paused"], "PAUSED")
    try:
        key = stage_file(tx.files, p)
        size = (tx.files / key).stat().st_size
    except ValueError:
        fail("INVALID_INPUT", "文件过大、格式不符或已损坏")
    except OSError:
        fail("DEPENDENCY_UNAVAILABLE", "文件存储不可用")
    row = tx.add(
        "artifacts",
        {
            "project_id": project_id,
            "run_id": run and run["id"],
            "mime": p["mime"],
            "size": size,
            "sha256": key,
            "available": True,
            "stale": False,
            "provenance": provenance,
        },
        {"source": p.get("source")},
    )
    return {"id": row["id"], "version": row["version"], "mime": p["mime"], "size": size, "sha256": key}


def raw_bytes(tx: Tx, material: dict, *, historical=False) -> bytes:
    """Internal byte verification. Callers must restrict access before releasing any bytes."""
    kind = material["kind"]
    require(kind in EVIDENCE, "EVIDENCE_MISMATCH")
    row = tx.get(EVIDENCE[kind], material["id"])
    require(row["version"] == material["version"], "EVIDENCE_MISMATCH")
    data = row["data"]
    if kind == "artifact":
        require(data["available"] and (historical or not data["stale"]), "EVIDENCE_MISMATCH")
        try:
            raw = tx.pending_inputs.get(row["id"])
            if raw is None:
                raw = read_file(tx.files, data["sha256"])
        except ValueError:
            fail("EVIDENCE_MISMATCH", "文件缺失或散列不符")
        require(len(raw) == data["size"], "EVIDENCE_MISMATCH")
    elif kind == "knowledge_version":
        require(data["body"] is not None and data["status"] != "rejected", "EVIDENCE_MISMATCH")
        raw = data["body"].encode()
    else:
        raw = rfc8785.dumps(data["payload"])
    require(_sha(raw) == data["sha256"] == material.get("sha256", data["sha256"]), "EVIDENCE_MISMATCH")
    return raw


def evidence(tx: Tx, material: dict) -> dict:
    return {
        **{k: material[k] for k in ("kind", "id", "version")},
        "sha256": _sha(raw_bytes(tx, material)),
    }


def check_evidence(tx: Tx, project_id: str, proof) -> bool:
    try:
        if isinstance(proof, list):
            return bool(proof) and all(check_evidence(tx, project_id, row) for row in proof)
        kind = proof["kind"]
        if kind not in EVIDENCE or not proof.get("sha256"):
            return False
        if kind in MATERIALS:
            binding(tx, project_id, proof)
        elif tx.get(EVIDENCE[kind], proof["id"])["data"]["project_id"] != project_id:
            return False
        raw_bytes(tx, proof)
        return True
    except (DomainError, KeyError, ValueError):
        return False


def _active_share(data, project_id, now):
    return next(
        (
            s
            for s in data["shares"]
            if s["target_project_id"] == project_id
            and not s["revoked_at"]
            and (s["expires_at"] is None or parse(s["expires_at"]) > now)
        ),
        None,
    )


def binding(tx: Tx, project_id: str, material: dict, *, agent_id=None, checkpoint=False, guard=False):
    """Resolve one authorized source. A share confers no rights to its provenance attachments."""
    kind = material["kind"]
    require(kind in MATERIALS, "INVALID_INPUT")
    row = tx.get(MATERIALS[kind], material["id"])
    data = row["data"]
    require(row["version"] == material["version"], "SNAPSHOT_STALE")
    ref_data = {k: material[k] for k in ("kind", "id", "version")}
    share = None
    auth_epoch = row["meta"].get("auth_epoch", 1)
    if kind == "artifact":
        require(data["project_id"] == project_id, "NOT_FOUND")
        require(data["available"] and not data["stale"], "SNAPSHOT_STALE")
        if citation := row["meta"].get("citation"):
            # Never send the reference answers with the calculation input.
            # Recheck the local citation even after a signed delivery.
            anchor = tx.get("artifacts", citation["id"])
            require(
                citation["kind"] == "artifact"
                and anchor["data"]["project_id"] == project_id
                and not anchor["meta"].get("citation"),
                "SNAPSHOT_STALE",
            )
            raw_bytes(tx, citation)
            if guard:
                tx.guard(lambda: raw_bytes(tx, citation))
        if row["meta"].get("expires_at"):
            expires = parse(row["meta"]["expires_at"])
            require(tx.now < expires, "SNAPSHOT_STALE")
            if guard:
                tx.guard(lambda: require(tx.now < expires, "SNAPSHOT_STALE"))
        if data["run_id"] and not checkpoint:
            run = tx.get("runs", data["run_id"])
            source_task = tx.get("tasks", run["data"]["task_id"])
            graph = tx.get("graphs", project_id)["data"]
            require(
                source_task["data"]["state"] == "succeeded"
                and not source_task["data"]["stale"]
                and source_task["id"] in graph["nodes"]
                and source_task["data"]["criteria_version"] == graph["criteria_version"]
                and ref_data in run["data"]["result_refs"]
                and source_task["meta"].get("accepted_run_id") == run["id"],
                "SNAPSHOT_STALE",
            )
        mode = "artifact"
    else:
        item = tx.get("knowledge", data["item_id"])
        facts = item["data"]
        require(data["status"] == "accepted", "SNAPSHOT_STALE")
        mode = "head"
        if facts["visibility"] == "project" and facts["project_id"] != project_id:
            share = _active_share(data, project_id, tx.now)
            require(share is not None, "NOT_FOUND")
            if guard and share["expires_at"]:
                expires = parse(share["expires_at"])
                tx.guard(lambda: require(tx.now < expires, "SNAPSHOT_STALE"))
            mode = "shared"
            auth_epoch = row["meta"].get("share_epochs", {}).get(share["id"], 1)
        else:
            if facts["visibility"] != "global":
                require(facts["project_id"] == project_id, "NOT_FOUND")
            require(facts["head_accepted_id"] == row["id"], "SNAPSHOT_STALE")
            if facts["visibility"] in ("agent_private", "session"):
                require(agent_id and agent_id == facts["owner_agent_id"], "NOT_FOUND")
            if facts["visibility"] == "session":
                require(tx.session_id and item["meta"].get("session") == tx.session_id, "NOT_FOUND")
    return {"ref": ref_data, "kind": mode, "share_id": share and share["id"], "auth_epoch": auth_epoch}


def _access(tx, task_id, agent_id, project_id, materials):
    agent = tx.get("agents", agent_id)
    spec = tx.get("agent_specs", agent["data"]["current_spec_id"])["data"]["spec"]
    scopes = {GLOBAL, *(row["id"] for row in tx.ancestors(project_id))}
    require(
        scopes.intersection(spec["context_scope_ids"]), "SCOPE_DENIED", "该执行身份没有项目上下文范围"
    )
    require(tx.allowed(agent_id, project_id, "context.read", task_id=task_id), "SCOPE_DENIED")
    for kind in {r["kind"] for r in materials}:
        action = "knowledge.read" if kind == "knowledge_version" else "artifact.read"
        require(tx.allowed(agent_id, project_id, action, task_id=task_id), "SCOPE_DENIED")


def guard_snapshot(tx: Tx, snapshot: dict):
    """Recheck expiring rights at commit time without re-reading any content."""
    data, meta = snapshot["data"], snapshot["meta"]
    if rid:=meta.get("retrieval_id"):
        from .facets import read
        read(tx,tx.get("retrievals",rid),guard=True)
    for b in data["bindings"]:
        if b["kind"] == "shared":
            version = tx.get("knowledge_versions", b["ref"]["id"])
            active = _active_share(version["data"], data["project_id"], tx.now)
            require(active and active["id"] == b["share_id"], "SNAPSHOT_STALE")
            if active["expires_at"]:
                expiry = parse(active["expires_at"])
                tx.guard(lambda expiry=expiry: require(tx.now < expiry, "SNAPSHOT_STALE"))
    tx.guard(lambda: _access(tx, meta["task_id"], meta["agent_id"], data["project_id"], data["refs"]))


def manifest_hash(manifest: dict) -> str:
    return digest(
        {key: value for key, value in manifest.items() if key not in ("manifest_hash", "stale")}
    )


def key(row):
    return row["kind"], row["id"], row["version"]


def required(tx, task):
    from . import goals

    project_id = task["data"]["project_id"]
    materials = list(task["data"]["required_inputs"])
    for previous in goals.predecessors(tx, task):
        if task["meta"].get("release_child"):
            continue
        require(goals.current_proof(tx, previous), "SNAPSHOT_STALE")
        if task["meta"].get("work_id") and previous["id"] not in task["meta"]["handoff_ids"]:
            continue
        run = tx.get("runs", previous["meta"]["accepted_run_id"])
        materials.extend(run["data"]["result_refs"])
    # Source CSV is a required check input only inside its own project.
    for material in list(materials):
        if material["kind"] != "knowledge_version":
            continue
        version = tx.get("knowledge_versions", material["id"])["data"]
        item = tx.get("knowledge", version["item_id"])["data"]
        if item["project_id"] == project_id:
            materials.extend(row for row in version["provenance"] if row["kind"] == "artifact")
    checkpoint = (
        tx.find("_points", task["meta"].get("recovery_point_id"))
        if task["meta"].get("recovery_point_id")
        else None
    )
    recovered = []
    if checkpoint:
        recovered = checkpoint["data"].get("checkpoint_refs", [])
        materials.extend(recovered)
    unique = sorted({key(row): row for row in materials}.values(), key=key)
    require(len(unique) <= 200, "INVALID_INPUT", "必需材料超过清单上限")
    return unique, recovered


def snapshot(tx: Tx, task: dict, agent: dict, spec=None, *, inspect_only=False) -> dict:
    data = task["data"]
    project_id = data["project_id"]
    prj = tx.get("projects", project_id)["data"]
    if spec is None:
        spec = tx.get("agent_specs", agent["data"]["current_spec_id"])
    require(
        spec["data"]["agent_id"] == agent["id"] and spec["id"] == agent["data"]["current_spec_id"],
        "SCOPE_DENIED",
    )
    materials, recovered = required(tx, task)
    _access(tx, task["id"], agent["id"], project_id, materials)
    bindings = [
        binding(tx, project_id, r, agent_id=agent["id"], checkpoint=r in recovered, guard=True)
        for r in materials
    ]
    inputs = [evidence(tx, r) for r in materials]
    limits = spec["data"]["spec"]["limits"]
    context_limit = min(200000, limits.get("context_limit", 200000))
    # The local deterministic runtime uses an explicit conservative UTF-8 byte budget.
    # Do not silently shorten a required criterion or omit evidence to fit a candidate.
    fixed = "\n".join([spec["data"]["spec"]["instructions"], data["objective"], *data["criteria"]])
    size = len(fixed.encode()) + len(rfc8785.dumps(inputs))
    for material in materials:
        source = tx.get(MATERIALS[material["kind"]], material["id"])["data"]
        size += source["size"] if material["kind"] == "artifact" else len(source["body"].encode())
    if task["meta"].get("retrieval_id"):
        from .facets import attach
        size += len(attach(tx,task).encode())
    require(size <= context_limit, "INVALID_INPUT", "必需输入超过上下文上限")
    if inspect_only:
        return {"id": None}
    policy_id = spec["data"]["spec"]["policy_id"]
    policy = tx.get("capabilities", policy_id)
    manifest = {
        "project_id": project_id,
        "spec_id": spec["id"],
        "graph_revision": prj["graph_revision"],
        "criteria_version": data["criteria_version"],
        "knowledge_epoch": prj["knowledge_epoch"],
        "global_epoch": tx.system["meta"].get("global_epoch", 0),
        "policy_version": policy["data"]["revision"],
        "coverage": "complete",
        "token_limit": context_limit,
        "refs": materials,
        "input_evidence": inputs,
        "bindings": bindings,
        "stale": False,
    }
    manifest["manifest_hash"] = manifest_hash(manifest)
    result = tx.add(
        "snapshots",
        deepcopy(manifest),
        {
            "agent_id": agent["id"],
            "task_id": task["id"],
            "checkpoint_refs": recovered,
            "policy_id": policy_id,
            "auth_epoch": agent["meta"].get("auth_epoch", 0),
            **{k:task["meta"][k] for k in ("retrieval_id","retrieval_digest") if k in task["meta"]},
            "retrieval": {
                "scope_ids": spec["data"]["spec"]["context_scope_ids"],
                "mandatory_refs": materials,
                "omitted_refs": [],
                "measurement": "utf8_bytes",
                "required_bytes": size,
            },
        },
    )
    guard_snapshot(tx, result)
    return result


def fresh(tx: Tx, snapshot: dict, *, equivalent=False) -> bool:
    data, meta = snapshot["data"], snapshot["meta"]
    project_id = data["project_id"]
    if data["stale"] or data["manifest_hash"] != manifest_hash(data):
        return False
    try:
        if rid:=meta.get("retrieval_id"):
            from .facets import read
            source=tx.get("retrievals",rid)
            require(meta["retrieval_digest"]==source["data"]["sha256"],"SNAPSHOT_STALE")
            read(tx,source)
        project = tx.get("projects", project_id)["data"]
        mission = tx.get("missions", project["mission_id"])["data"]
        if not equivalent and project["graph_revision"] != data["graph_revision"]:
            return False
        if data["criteria_version"] != mission["criteria_version"]:
            return False
        if data["coverage"] != "complete" and (
            data["knowledge_epoch"] != project["knowledge_epoch"]
            or data["global_epoch"] != tx.system["meta"].get("global_epoch", 0)
        ):
            return False
        policy = tx.get("capabilities", meta["policy_id"])["data"]
        if not policy["enabled"] or policy["revision"] != data["policy_version"]:
            return False
        agent = tx.get("agents", meta["agent_id"])
        if agent["meta"].get("auth_epoch", 0) != meta["auth_epoch"]:
            return False
        # A submitted author's temporary execution lease is not a retention
        # policy. After owner sign-off still verify the immutable evidence,
        # scope epoch and each input binding, including material expiry.
        if not (
            equivalent
            and meta.get("owner_accepted")
            and tx.get("applications", meta["owner_accepted"])["meta"]["status"] == "accepted"
        ):
            _access(tx, meta["task_id"], meta["agent_id"], project_id, data["refs"])
        for r, proof, bound in zip(data["refs"], data["input_evidence"], data["bindings"], strict=True):
            if (
                key(proof) != key(r)
                or binding(
                    tx, project_id, r, agent_id=meta["agent_id"], checkpoint=r in meta["checkpoint_refs"]
                )
                != bound
            ):
                return False
            raw_bytes(tx, proof)
    except (DomainError, KeyError, ValueError):
        return False
    return True


def context(tx: Tx, run: dict) -> dict:
    from . import execution

    execution.validate(tx, run)
    rd = run["data"]
    require(rd["segment_kind"] != "dispatch" and "context.read" in tx.actions(run), "SCOPE_DENIED")
    snap = tx.get("snapshots", rd["snapshot_id"])
    require(fresh(tx, snap), "SNAPSHOT_STALE")
    guard_snapshot(tx, snap)
    data = snap["data"]
    require(data["manifest_hash"] == run["meta"]["binding"]["input_manifest_hash"], "SNAPSHOT_STALE")
    project_id = data["project_id"]
    task = tx.get("tasks", rd["task_id"])
    spec = tx.get("agent_specs", data["spec_id"])["data"]["spec"]
    text = "\n".join([spec["instructions"], task["data"]["objective"], *task["data"]["criteria"]])
    # Raw inputs travel exclusively through the per-Run evidence route.
    require(len(text.encode()) <= data["token_limit"], "INVALID_INPUT", "指令超过上下文上限")
    return {
        "snapshot_id": snap["id"],
        "project_id": project_id,
        "graph_revision": data["graph_revision"],
        "refs": data["refs"],
        "rendered_text": text,
        "token_limit": data["token_limit"],
        "coverage": data["coverage"],
        "coverage_reason": None,
        "graph_refs": [ref(task)],
        "team_refs": [
            ref(t)
            for t in tx.all("teams")
            if t["data"]["project_id"] == project_id
            and any(m["agent_id"] == rd["agent_id"] and not m["left_at"] for m in t["data"]["members"])
        ][:200],
        "actions": run["meta"].get("actions", []),
        "allowed_actions": tx.actions(run),
        "input_manifest_hash": data["manifest_hash"],
        "input_evidence": data["input_evidence"],
    }


def content(tx: Tx, kind: str, id: str, version: int, review_id=None, run=None) -> bytes:
    from . import execution, verification

    material = {"kind": kind, "id": id, "version": version}
    if tx.actor["role"] == "E":
        scope = tx.actor.get("review_id")
        require(scope and review_id in (None, scope), "SCOPE_DENIED")
        review_id = scope
    if review_id:
        require(run is None, "SCOPE_DENIED")
        allowed = verification.readable(tx, tx.get("reviews", review_id))
    elif run is not None:
        execution.validate(tx, run)
        require(run["data"]["segment_kind"] != "dispatch", "SCOPE_DENIED")
        snap = tx.get("snapshots", run["data"]["snapshot_id"])
        require(fresh(tx, snap), "SNAPSHOT_STALE")
        guard_snapshot(tx, snap)
        if kind in MATERIALS:
            require(
                ("artifact.read" if kind == "artifact" else "knowledge.read") in tx.actions(run),
                "SCOPE_DENIED",
            )
        allowed = snap["data"]["input_evidence"]
        if run["meta"].get("mode") == "managed":
            direct = tx.get("tasks", run["data"]["task_id"])["data"]["required_inputs"]
            allowed = [v for v in allowed if any(key(v) == key(r) for r in direct)]
        if kind == "receipt":
            allowed = [a["receipt"] for a in run["meta"].get("actions", []) if a.get("receipt")]
    else:
        require(tx.actor["role"] == "O" and kind == "artifact", "SCOPE_DENIED")
        # The owner may inspect a prior edition. No run, review or proof uses this branch.
        return raw_bytes(tx, material, historical=True)
    found = next((ev for ev in allowed if key(ev) == key(material)), None)
    require(found is not None, "NOT_FOUND")
    return raw_bytes(tx, found)


def _source(tx, project_id, row, agent_id=None, author_run_id=None):
    if row["kind"] in MATERIALS:
        own = bool(
            author_run_id
            and row["kind"] == "artifact"
            and tx.get("artifacts", row["id"])["data"]["run_id"] == author_run_id
        )
        binding(tx, project_id, row, agent_id=agent_id, checkpoint=own, guard=True)
        raw_bytes(tx, row)
        return
    # Provenance is not permission to read arbitrary objects.
    names = {
        "task": "tasks",
        "run": "runs",
        "message": "messages",
        "decision": "decisions",
        "review": "reviews",
        "knowledge_item": "knowledge",
        "project": "projects",
    }
    require(row["kind"] in names, "INVALID_INPUT")
    source = tx.get(names[row["kind"]], row["id"])
    require(tx.project(source) == project_id, "NOT_FOUND")
    require(row["version"] == source["version"], "STALE_VERSION")


def _propose(tx, p, expected):
    project = p["project_id"]
    tx.get("projects", project)
    require(tx.scope_active(project), "SCOPE_DENIED")
    actor = tx.actor
    run = tx.get("runs", actor["run_id"]) if actor["role"] == "R" else None
    agent_id = run and run["data"]["agent_id"]
    private = p["visibility"] in ("agent_private", "session")
    if private:
        require(agent_id, "SCOPE_DENIED")
    if p["visibility"] == "session":
        require(tx.session_id, "SCOPE_DENIED")
    if run:
        require(tx.project(run) == project, "SCOPE_DENIED")
        _access(
            tx,
            run["data"]["task_id"],
            agent_id,
            project,
            [r for r in p["provenance"] if r["kind"] in MATERIALS],
        )
        frozen = tx.get("snapshots", run["data"]["snapshot_id"])["data"]["refs"]
        for row in p["provenance"]:
            own = (
                row["kind"] == "artifact"
                and tx.get("artifacts", row["id"])["data"]["run_id"] == run["id"]
            )
            require(own or row in frozen or row == ref(run), "SCOPE_DENIED")
    for source in p["provenance"]:
        _source(tx, project, source, agent_id, run and run["id"])
    if p["item_id"]:
        item = tx.get("knowledge", p["item_id"])
        data = item["data"]
        require(project == data["project_id"] and p["visibility"] == data["visibility"], "SCOPE_DENIED")
        if private:
            require(agent_id == data["owner_agent_id"], "NOT_FOUND")
        if p["visibility"] == "session":
            require(tx.session_id == item["meta"].get("session"), "NOT_FOUND")
        tx.check_version(item, expected)
        require(data["accepted_revision"] == p["base_revision"], "STALE_VERSION")
        tx.touch(item)
    else:
        require(expected is None and not p["base_revision"])
        item = tx.add(
            "knowledge",
            {
                "project_id": project,
                "visibility": p["visibility"],
                "owner_agent_id": agent_id if private else None,
                "head_accepted_id": None,
                "accepted_revision": 0,
                "revision_refs": [],
            },
            {"session": tx.session_id if p["visibility"] == "session" else None, "next": 1},
        )
    revision = item["meta"]["next"]
    author = agent_id or actor["id"]
    version = tx.add(
        "knowledge_versions",
        {
            "item_id": item["id"],
            "revision": revision,
            "base_revision": p["base_revision"],
            "status": "proposed",
            "body": p["body"],
            "author_id": author,
            "author_run_id": run and run["id"],
            "sha256": _sha(p["body"].encode()),
            "provenance": p["provenance"],
            "shares": [],
        },
        {
            "project_id": project,
            "owner_global_consent": actor["role"] == "O" and p["visibility"] == "global",
            "share_epochs": {},
        },
    )
    item["meta"]["next"] += 1
    item["data"]["revision_refs"] = (item["data"]["revision_refs"] + [ref(version)])[-200:]
    return item


def _bump(tx, project_id, global_change=False):
    from . import goals

    project = tx.get("projects", project_id)
    tx.touch(project)["data"]["knowledge_epoch"] += 1
    if global_change:
        tx.private(tx.system)
        tx.system["meta"]["global_epoch"] = tx.system["meta"].get("global_epoch", 0) + 1
    for project in tx.all("projects"):
        if global_change or project["id"] == project_id:
            goals.refresh(tx, project["id"])


def _review(tx, item, version, p):
    from .verification import VERIFIER

    actor = tx.actor
    data, doc = item["data"], version["data"]
    require(actor["role"] in ("V", "O") and actor["id"] != doc["author_id"], "REVIEW_CONFLICT")
    require(actor["role"] != "V" or actor["id"] == VERIFIER, "REVIEW_CONFLICT")
    require(
        doc["status"] == "proposed" and data["accepted_revision"] == doc["base_revision"], "STALE_VERSION"
    )
    require(tx.scope_active(data["project_id"]), "SCOPE_DENIED")
    prior=data["head_accepted_id"]
    if p["verdict"] == "accepted":
        if data["visibility"] == "global":
            require(version["meta"]["owner_global_consent"] or actor["role"] == "O", "SCOPE_DENIED")
            version["meta"]["owner_global_consent"] = True
        for source in doc["provenance"]:
            _source(tx, data["project_id"], source, data["owner_agent_id"], doc["author_run_id"])
        data.update(head_accepted_id=version["id"], accepted_revision=doc["revision"])
    tx.private(version)
    doc["status"] = p["verdict"]
    version["meta"].update(reviewer_id=actor["id"], reason=p["reason"], reviewed_at=stamp(tx.now))
    tx.touch(item)
    if doc["status"] == "accepted":
        _bump(tx, data["project_id"], data["visibility"] == "global")
        if prior and tx.settings.m4 and tx.find("facets",prior):
            from .facets import invalidate
            invalidate(tx,prior)
    return item


def _share(tx, item, version, p):
    require(tx.actor["role"] == "O", "SCOPE_DENIED")
    doc = version["data"]
    require(item["data"]["visibility"] == "project" and doc["status"] == "accepted", "SCOPE_DENIED")
    target = p["target_project_id"]
    tx.get("projects", target)
    require(item["data"]["project_id"] != target)
    existing = next(
        (s for s in doc["shares"] if s["target_project_id"] == target and not s["revoked_at"]), None
    )
    if p["action"] == "share":
        require(tx.scope_active(target) and tx.scope_active(item["data"]["project_id"]), "SCOPE_DENIED")
        require(not p["expires_at"] or parse(p["expires_at"]) > tx.now)
        require(not _active_share(doc, target, tx.now), "INVALID_TRANSITION")
        if existing:
            existing["revoked_at"] = stamp(tx.now)
        share = {
            "id": uid(),
            "target_project_id": target,
            "expires_at": p["expires_at"],
            "purpose": p["purpose"],
            "revoked_at": None,
        }
        require(len(doc["shares"]) < 200, "INVALID_INPUT", "分享记录过多")
        doc["shares"].append(share)
        version["meta"]["share_epochs"][share["id"]] = item["version"] + 1
    else:
        require(
            existing
            and existing["purpose"] == p["purpose"]
            and existing["expires_at"] == p["expires_at"],
            "STALE_VERSION",
        )
        existing["revoked_at"] = stamp(tx.now)
    tx.private(version)
    tx.touch(item)
    # Published read views must become unusable after a revocation or replacement.
    tx.private(tx.system)["meta"]["auth_epoch"] += 1
    _bump(tx, target)
    return item


def command(tx: Tx, name: str, p: dict, expected: int | None) -> dict:
    if name == "knowledge.propose":
        return _propose(tx, p, expected)
    version = tx.get("knowledge_versions", p["version_id"])
    item = tx.get("knowledge", version["data"]["item_id"])
    tx.check_version(item, expected)
    if name == "knowledge.review":
        return _review(tx, item, version, p)
    require(name == "knowledge.share")
    return _share(tx, item, version, p)


CHAT_BYTES = 2048
INTAKE_BYTES = 8192


def conversation_file(attachment, *, intake=False):
    """Verify a pasted UTF-8 snapshot. Never dereference a path or inherit project access."""
    if attachment is None:
        return None
    name, text = attachment["name"], attachment["text"]
    limit = INTAKE_BYTES if intake else CHAT_BYTES
    require(
        re.fullmatch(r"[^./\\:\x00-\x1f\x7f][^/\\:\x00-\x1f\x7f]*\.(?:txt|csv|md)", name, re.IGNORECASE)
        and not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", text)
        and len(text.encode("utf-8")) <= limit,
        "INVALID_INPUT",
        f"请选择不超过 {limit:,} 字节的 UTF-8 文本、Markdown 或 CSV 文件。",
    )
    require(hashlib.sha256(text.encode("utf-8")).hexdigest() == attachment["sha256"], "EVIDENCE_MISMATCH")
    return dict(attachment)
