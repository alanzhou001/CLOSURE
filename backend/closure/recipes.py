"""Immutable skill versions and independent grants for a shipped read-only tool."""

import csv
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from . import crew_tools, crosscheck, goals, knowledge, mandates
from .core import DomainError, digest, fail, ref, require, stamp


def _source(tx, task_id):
    task = tx.get("tasks", task_id)
    app = tx.find("applications", task["meta"].get("work_id"))
    require(
        app
        and app["meta"]["status"] == "accepted"
        and task["meta"]["assignment"]["plan"]["method"] == "compare"
        and goals._tree_current(tx, task, {}),
        "SCOPE_DENIED",
        "仅可从仍有效、已由你签收的差异复算任务提出技能。",
    )
    run = tx.get("runs", task["meta"]["accepted_run_id"])
    [material] = task["data"]["required_inputs"]
    [proof] = run["data"]["result_refs"]
    return task, app, material, proof


def _signature(data):
    return digest(
        [
            crew_tools.REVISION,
            {
                k: data[k]
                for k in (
                    "project_id",
                    "name",
                    "task_id",
                    "previous_id",
                    "tool",
                    "columns",
                    "revision",
                    "description",
                )
            },
        ]
    )


def _valid(tx, row):
    d = row["data"]
    require(d["sha256"] == _signature(d), "SNAPSHOT_STALE")
    task, _, _, _ = _source(tx, d["task_id"])
    require(tx.scope_active(tx.project(task)), "SCOPE_DENIED")


def _propose(tx, p, expected):
    task, app, _, _ = _source(tx, p["task_id"])
    tx.check_version(task, expected)
    pid = tx.project(task)
    require(tx.scope_active(pid), "SCOPE_DENIED")
    old = tx.get("recipes", p["previous_id"]) if p["previous_id"] else None
    versions = [r for r in tx.all("recipes") if tx.project(r) == pid and r["data"]["name"] == p["name"]]
    require(not any(r["data"]["state"] == "pending" for r in versions), "STALE_VERSION")
    require(
        (not old and not versions) or (old in versions and old["data"]["state"] == "active"),
        "STALE_VERSION",
    )
    d = dict(
        **p,
        project_id=pid,
        tool=crew_tools.TOOLS["compare"],
        revision=len(versions) + 1,
        state="pending",
        checked_at=None,
        reason=None,
    )
    return tx.add(
        "recipes",
        dict(**d, sha256=_signature(d)),
        dict(application_id=app["id"], original=app["meta"]["policy"]["columns"]),
    )


def run_tool(raw, columns):
    # Isolated interpreter and cwd, empty environment, bounded I/O, no file
    # handles from the service. Crucially the input is never executable.
    payload = json.dumps(dict(source=raw, columns=columns), ensure_ascii=False).encode()
    require(len(payload) <= 256 * 1024, "INVALID_INPUT")
    try:
        with tempfile.TemporaryDirectory() as folder:
            proc = subprocess.run(
                [sys.executable, "-I", "-B", str(Path(__file__).with_name("recipe_runner.py").resolve())],
                input=payload,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env={},
                close_fds=True,
                cwd=folder,
                timeout=5,
                check=True,
            )
        result = json.loads(proc.stdout)
        require(digest(result) == digest(crosscheck.difference(raw, columns)), "EVIDENCE_MISMATCH")
        return result
    except (
        OSError,
        subprocess.SubprocessError,
        ArithmeticError,
        KeyError,
        ValueError,
        csv.Error,
        IndexError,
    ):
        fail("EVIDENCE_MISMATCH", "隔离检查失败，未启用该版本。")


def _check(tx, row):
    d = row["data"]
    require(d["state"] == "pending", "INVALID_TRANSITION")
    previous = tx.get("recipes", d["previous_id"]) if d["previous_id"] else None
    require(not previous or previous["data"]["state"] == "active", "STALE_VERSION")
    tx.touch(row)["data"]["checked_at"] = stamp(tx.now)
    try:
        _valid(tx, row)
        _, _, source, proof = _source(tx, d["task_id"])
        expected = crew_tools.unpack(knowledge.raw_bytes(tx, proof).decode())["evidence"]
        result = run_tool(knowledge.raw_bytes(tx, source).decode(), d["columns"])
        require(result == expected, "EVIDENCE_MISMATCH")
        # Also reject swaps that happen to match an all-zero source.
        require(d["columns"] == row["meta"]["original"], "EVIDENCE_MISMATCH")
    except DomainError as exc:
        d.update(state="failed", reason=exc.code)
        return row
    if previous:
        tx.touch(previous)["data"]["state"] = "superseded"
    d.update(state="active", reason="复算与签收证据一致")
    return row


def _rollback(tx, row):
    d = row["data"]
    require(d["state"] == "active" and d["previous_id"], "INVALID_TRANSITION")
    require(
        not any(
            r["data"]["previous_id"] == row["id"] and r["data"]["state"] == "pending"
            for r in tx.all("recipes")
        ),
        "STALE_VERSION",
    )
    old = tx.get("recipes", d["previous_id"])
    require(old["data"]["state"] == "superseded", "STALE_VERSION")
    _valid(tx, old)
    tx.touch(old)["data"]["state"] = "active"
    tx.touch(row)["data"].update(state="rolled_back", reason="已回退至 v" + str(old["data"]["revision"]))
    return row


def _license(tx, p, expected):
    keys = ("recipe_id", "project_id", "identity_id")
    r = next((x for x in tx.all("licenses") if all(x["data"][k] == p[k] for k in keys)), None)
    if r:
        require(expected is not None, "INVALID_INPUT")
        tx.check_version(r, expected)
    else:
        require(expected is None and p["permission"] != "revoked", "STALE_VERSION")
    seat = None
    if p["permission"] != "revoked":
        recipe = tx.get("recipes", p["recipe_id"])
        require(recipe["data"]["state"] == "active", "INVALID_TRANSITION")
        _valid(tx, recipe)
        seat = mandates.participant(tx, p["project_id"], p["identity_id"])
        require(seat and tx.scope_active(p["project_id"]), "SCOPE_DENIED")
    d = dict(**p, at=stamp(tx.now))
    m = dict(seat=seat and seat["id"])
    if not r:
        return tx.add("licenses", d, m)
    tx.touch(r)["data"] = d
    r["meta"].update(m)
    return r


def _invoke(tx, p, expected):
    license = tx.get("licenses", p["license_id"])
    tx.check_version(license, expected)
    terms = license["data"]
    pid = terms["project_id"]
    require(terms["permission"] == "execute" and tx.scope_active(pid), "SCOPE_DENIED")
    seat = mandates.participant(tx, pid, terms["identity_id"])
    require(seat and seat["id"] == license["meta"]["seat"], "SCOPE_DENIED")
    recipe = tx.get("recipes", terms["recipe_id"])
    d = recipe["data"]
    require(d["state"] == "active", "INVALID_TRANSITION")
    _valid(tx, recipe)
    material = tx.get("artifacts", p["source_id"])
    require(
        tx.project(material) == pid
        and not material["data"]["run_id"]
        and material["data"]["mime"] == "text/csv",
        "SCOPE_DENIED",
    )
    aid = seat["data"]["agent_id"]
    knowledge._access(tx, None, aid, pid, [ref(material)])
    knowledge.binding(tx, pid, ref(material), agent_id=aid, guard=True)
    out = run_tool(knowledge.raw_bytes(tx, ref(material)).decode(), d["columns"])
    summary = "、".join(r["group"] + " " + r["delta"] + " " + r["unit"] for r in out["rows"])
    return tx.add(
        "invocations",
        dict(
            **p,
            project_id=pid,
            identity_id=terms["identity_id"],
            recipe_id=recipe["id"],
            revision=d["revision"],
            sha256=d["sha256"],
            at=stamp(tx.now),
            result_hash=digest(out),
            summary=summary[:480],
        ),
        dict(grant=ref(license), input=knowledge.evidence(tx, ref(material)), result=out),
    )


def command(tx, name, p, version):
    if name == "recipe.propose":
        return _propose(tx, p, version)
    if name == "recipe.license":
        return _license(tx, p, version)
    if name == "recipe.invoke":
        return _invoke(tx, p, version)
    row = tx.get("recipes", p["recipe_id"])
    tx.check_version(row, version)
    if name == "recipe.check":
        return _check(tx, row)
    require(name == "recipe.rollback")
    return _rollback(tx, row)
