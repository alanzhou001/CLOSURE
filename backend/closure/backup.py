"""M1 local checkpoint and isolated readback, never a production failover."""

import hashlib
import json
import os
import shutil
import tempfile
from importlib import import_module
from pathlib import Path

from .core import require, stamp, uid
from .knowledge import read_file

TABLES = [
    t for t in import_module("migrations.versions.0001_core").tables if t not in ("tokens", "views")
]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(kernel, actor, destination):
    require(actor["role"] == "O", "SCOPE_DENIED")
    target = Path(destination)
    require(not os.path.lexists(target))
    stage = Path(tempfile.mkdtemp(dir=target.parent, prefix=".checkpoint-"))

    def snapshot(tx):
        manifest = dict(schema="0001", cursor=tx.seq, created_at=stamp(tx.now), tables={}, files=[])
        with tx.c.connection.driver_connection.cursor() as cursor:
            for name in TABLES:
                file = stage / (name + ".copy")
                with cursor.copy(f"COPY {name} TO STDOUT") as reader, file.open("wb") as f:
                    for block in reader:
                        f.write(block)
                manifest["tables"][name] = sha(file)
        (stage / "files").mkdir(mode=0o700)
        for key in sorted({r["data"]["sha256"] for r in tx.all("artifacts")}):
            (stage / "files" / key).write_bytes(read_file(tx.files, key))
            manifest["files"].append(key)
        (stage / "manifest.json").write_text(json.dumps(manifest, sort_keys=True))

    try:
        kernel.atomic(snapshot, actor)
        stage.rename(target)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    return target


def readback(source, empty_engine, files):
    """Load only into an empty, already migrated, independent namespace. Leave execution locked."""
    source = Path(source)
    info = json.loads((source / "manifest.json").read_bytes())
    require(info["schema"] == "0001" and set(info["tables"]) == set(TABLES))
    files.mkdir(mode=0o700, exist_ok=False)
    with empty_engine.begin() as c:
        sql = c.exec_driver_sql
        require(
            all(not sql("SELECT 1 FROM " + t + " LIMIT 1").first() for t in TABLES + ["tokens", "views"])
        )
        with c.connection.driver_connection.cursor() as cursor:
            for name in TABLES:
                path = source / (name + ".copy")
                require(not path.is_symlink() and sha(path) == info["tables"][name], "EVIDENCE_MISMATCH")
                with cursor.copy(f"COPY {name} FROM STDIN") as writer:
                    writer.write(path.read_bytes())
        keys = set(sql("SELECT data->>'sha256' FROM resources WHERE kind='artifacts'").scalars())
        require(keys == set(info["files"]), "EVIDENCE_MISMATCH")
        for key in keys:
            (files / key).write_bytes(read_file(source / "files", key))
        require(sql("SELECT seq FROM control").scalar_one() == info["cursor"])
        sql(
            """UPDATE resources SET version=version+1,
            data=data || '{"paused":true,"reason":"Readback only"}'::jsonb,
            meta=meta || jsonb_build_object('instance_epoch',%s::text,'readback',true)
            WHERE kind='system'""",
            (uid(),),
        )
    return info
