"""Checkpoint and verified restore. M1 readback remains permanently locked."""

import hashlib
import json
import os
import shutil
import tempfile
from importlib import import_module
from pathlib import Path

from .contract import VERSION
from .core import DomainError, Tx, fail, require, stamp, uid
from .knowledge import read_file

TABLES = [
    t for t in import_module("migrations.versions.0001_core").tables if t not in ("tokens", "views")
]
APP = VERSION
REVISION = "0008"


def sha(path):
    with Path(path).open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def verified_json(path, expected):
    path = Path(path)
    require(not path.is_symlink() and path.is_file(), "EVIDENCE_MISMATCH")
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == expected, "EVIDENCE_MISMATCH")
    try:
        obj = json.loads(raw)
    except (ValueError, RecursionError):
        fail("EVIDENCE_MISMATCH")
    require(isinstance(obj, dict), "EVIDENCE_MISMATCH")
    return obj


def _watermarks(c):
    sql = c.exec_driver_sql
    seq, floor = sql("select seq,floor from control where id=1").one()
    counts = {name: sql("SELECT count(*) FROM " + name).scalar_one() for name in TABLES}
    require(0 <= floor <= seq and counts["events"] == counts["outbox"] == seq, "EVIDENCE_MISMATCH")
    require(sql("select coalesce(max(seq),0) from events").scalar_one() == seq, "EVIDENCE_MISMATCH")
    delivered, failed, unacknowledged = sql("""
        SELECT count(*) FILTER (WHERE delivered),count(*) FILTER (WHERE failed),
               count(*) FILTER (WHERE delivered AND r.event_id IS NULL)
        FROM outbox o LEFT JOIN consumer_receipts r ON r.event_id=o.event_id AND r.consumer='projection'
    """).one()
    require(not unacknowledged, "EVIDENCE_MISMATCH")
    return {
        "cursor": seq,
        "floor": floor,
        "counts": counts,
        "delivery": {
            "delivered": delivered,
            "failed": failed,
            "pending": seq - delivered - failed,
            "consumed": counts["consumer_receipts"],
        },
    }


def _pending(tx):
    return {
        "runs": sorted(
            r["id"] for r in tx.all("runs") if r["data"]["state"] in ("queued", "running", "unknown")
        ),
        "attempts": sorted(
            a["id"] for a in tx.all("_attempts") if a["data"]["state"] in ("dispatching", "unknown")
        ),
        "approvals": sorted(
            a["id"] for a in tx.all("approvals") if a["data"]["status"] in ("pending", "approved")
        ),
        "turns": sorted(
            r["id"] for r in tx.all("turns") if r["data"]["state"] in ("queued", "running", "unknown")
        ),
        "model_costs": sorted(
            a["id"] for a in tx.all("_m2_calls") if a["data"].get("actual_micro_usd") is None
        ),
        "charges": sorted(
            a["id"] for a in tx.all("_charges") if a["data"]["state"] in ("started", "unknown")
        ),
    }


def save(kernel, actor, destination, *, recovery=False):
    """Recovery checkpoints additionally require a paired owner and paused, drained execution."""
    require(actor["role"] == "O", "SCOPE_DENIED")
    target = Path(destination)
    require(not os.path.lexists(target))
    stage = Path(tempfile.mkdtemp(dir=target.parent, prefix=".checkpoint-"))

    def snapshot(tx):
        revision = tx.c.exec_driver_sql("select version_num from alembic_version").scalar_one()
        require(revision == REVISION, "FEATURE_DISABLED")
        manifest = dict(
            format=2,
            schema=revision,
            app=APP,
            instance_epoch=tx.system["meta"]["instance_epoch"],
            created_at=stamp(tx.now),
            pending=_pending(tx),
            tables={},
            files=[],
            file_sizes={},
            **_watermarks(tx.c),
        )
        if recovery:
            from .recovery import checkpoint

            manifest["recovery"] = checkpoint(tx)
        with tx.c.connection.driver_connection.cursor() as cursor:
            for name in TABLES:
                file = stage / (name + ".copy")
                with cursor.copy(f"COPY {name} TO STDOUT") as reader, file.open("wb") as f:
                    for block in reader:
                        f.write(block)
                manifest["tables"][name] = sha(file)
        (stage / "files").mkdir(mode=0o700)
        for key in sorted({r["data"]["sha256"] for r in tx.all("artifacts")}):
            payload = read_file(tx.files, key)
            (stage / "files" / key).write_bytes(payload)
            manifest["files"].append(key)
            manifest["file_sizes"][key] = len(payload)
        (stage / "manifest.json").write_text(json.dumps(manifest, sort_keys=True))

    try:
        kernel.atomic(snapshot, actor)
        stage.rename(target)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    return target


def readback(source, empty_engine, files):
    """M1 inspection only. It cannot be converted into a running restore."""
    return _load(Path(source), empty_engine, Path(files), None)


def restore(source, empty_engine, files, *, manifest_sha256):
    """Restore a pinned recovery checkpoint to a fresh, offline, migrated PostgreSQL target."""
    require(isinstance(manifest_sha256, str) and len(manifest_sha256) == 64, "EVIDENCE_MISMATCH")
    return _load(Path(source), empty_engine, Path(files), manifest_sha256)


def _load(source, engine, files, pin):
    from .kernel import Kernel, Settings

    require(
        not os.path.lexists(files) and not source.is_symlink() and not (source / "files").is_symlink(),
        "INVALID_INPUT",
    )
    manifest = source / "manifest.json"
    info = verified_json(manifest, pin if pin else sha(manifest))
    require(
        info.get("format") == 2
        and info.get("app") == APP
        and info.get("schema") == REVISION
        and set(info.get("tables", {})) == set(TABLES),
        "EVIDENCE_MISMATCH",
    )
    if pin:
        require(
            info.get("recovery"),
            "EVIDENCE_MISMATCH",
        )
    files.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    stage = Path(tempfile.mkdtemp(dir=files.parent, prefix=".restore-"))
    promoted = False
    try:
        with engine.begin() as c:
            sql = c.exec_driver_sql
            require(
                sql("select version_num from alembic_version").scalar_one() == REVISION,
                "FEATURE_DISABLED",
            )
            sql("LOCK TABLE " + ",".join(TABLES + ["tokens", "views"]) + " IN ACCESS EXCLUSIVE MODE")
            require(
                all(
                    not sql("SELECT 1 FROM " + t + " LIMIT 1").first()
                    for t in TABLES + ["tokens", "views"]
                )
            )
            with c.connection.driver_connection.cursor() as cursor:
                for name in TABLES:
                    path = source / (name + ".copy")
                    require(not path.is_symlink() and path.is_file(), "EVIDENCE_MISMATCH")
                    # Hash the same bytes passed to COPY, not a separate preliminary read.
                    payload = path.read_bytes()
                    require(
                        hashlib.sha256(payload).hexdigest() == info["tables"][name], "EVIDENCE_MISMATCH"
                    )
                    with cursor.copy(f"COPY {name} FROM STDIN") as writer:
                        writer.write(payload)
            keys = set(sql("SELECT data->>'sha256' FROM resources WHERE kind='artifacts'").scalars())
            require(sorted(keys) == info["files"], "EVIDENCE_MISMATCH")
            for key in keys:
                raw = read_file(source / "files", key)
                if info.get("format") == 2:
                    require(info["file_sizes"][key] == len(raw), "EVIDENCE_MISMATCH")
                (stage / key).write_bytes(raw)
            watermarks = _watermarks(c)
            require(watermarks["cursor"] == info["cursor"], "EVIDENCE_MISMATCH")
            if info.get("format") == 2:
                require(
                    all(info[field] == value for field, value in watermarks.items()), "EVIDENCE_MISMATCH"
                )
            if pin:
                from .recovery import initialize
                from .store import persist

                tx = Tx(c, Kernel.internal, Settings(stage, stage / "unused"), info["cursor"])
                require(_pending(tx) == info["pending"], "EVIDENCE_MISMATCH")
                initialize(tx, info, pin)
                persist(tx)
            else:
                sql(
                    """UPDATE resources SET version=version+1,
                    data=data || '{"paused":true,"live_effects":false,"reason":"Readback only"}'::jsonb,
                    meta=meta || jsonb_build_object('instance_epoch',%s::text,'readback',true)
                    WHERE kind='system'""",
                    (uid(),),
                )
            sql("SET CONSTRAINTS ALL IMMEDIATE")
            require(not os.path.lexists(files))
            stage.rename(files)
            promoted = True
    except DomainError:
        raise
    except (KeyError, ValueError, OSError) as error:
        raise DomainError("EVIDENCE_MISMATCH", "Checkpoint could not be verified") from error
    finally:
        if not promoted:
            shutil.rmtree(stage, ignore_errors=True)
    return info
