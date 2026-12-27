"""T24, T25, T26 and T27. Interrupted and restarted M4 work keeps its costs, ownership and isolation."""

import os
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import httpx
import pytest

from closure import backup, dialogue, recovery
from closure.client import Client
from closure.contract import ROOT
from closure.core import DomainError
from closure.db import migrate
from closure.kernel import Kernel, Settings

from tests.private_pg import _pg_bin
from tests.test_m4_connections import data, frames, perform
from tests.test_m4_dialogue import file, prepare, send, start
from tests.test_m4_upgrade import empty
from tests.test_workbench import server


def test_t24_t27_unknown_dialogue_survives_restore_without_unfreezing(kernel, tmp_path):
    async def handler(req):
        if b"Reply with exactly OK" in req.content:
            return httpx.Response(200, content=data(frames()))
        raise httpx.ReadError("missing provider receipt")

    k = kernel
    actor, seen, person, route, _ = prepare(k, tmp_path, callback=handler)
    thread = start(k, actor, person)
    work = send(k, actor, thread, route, "test unknown receipt", file())
    assert perform(k, work)["state"] == "unknown"
    k.command("system.pause", dict(paused=True, reason="checkpoint"), actor=actor)
    target = backup.save(k, actor, tmp_path / "checkpoint", recovery=True)
    with empty() as (new, _):
        migrate(new)
        manifest = backup.restore(
            target, new, tmp_path / "files-2", manifest_sha256=backup.sha(target / "manifest.json")
        )
        copy = Kernel(
            new,
            Settings(
                files=tmp_path / "files-2",
                receiver=tmp_path / "new-receiver",
                m4=True,
                chat=k.settings.chat,
            ),
        )
        assert manifest["pending"]["turns"] == [work]
        assert set(manifest["pending"]["model_costs"]) == {a["id"] for a in k.rows("_m2_calls")}
        for kind in ("_m2_calls", "turns", "conversations", "connections", "identities"):
            assert k.rows(kind) == copy.rows(kind)
        assert copy.rows("system")[0]["data"]["paused"]
        assert not copy.atomic(dialogue.enabled)
        with pytest.raises(DomainError) as exc:
            copy.atomic(recovery._paused)
        assert exc.value.code == "EFFECT_UNKNOWN"
        copy.atomic(dialogue.recover)
        assert perform(copy, work)["state"] == "unknown"
        assert len(seen) == 2


def test_t24_t27_queued_dialogue_fences_recovery_checkpoint(kernel, tmp_path):
    k = kernel
    actor, seen, person, route, _ = prepare(k, tmp_path)
    thread = start(k, actor, person)
    work = send(k, actor, thread, route, "queued on pause")
    k.command("system.pause", dict(paused=True, reason="stop"), actor=actor)
    with pytest.raises(DomainError) as exc:
        backup.save(k, actor, tmp_path / "active", recovery=True)
    assert exc.value.code == "CAPACITY_BUSY"
    assert not (tmp_path / "active").exists()
    k.command("turn.cancel", dict(**thread, turn_id=work), 1, actor)
    assert perform(k, work)["state"] == "cancelled"
    assert backup.save(k, actor, tmp_path / "paused", recovery=True).exists()
    assert len(seen) == 1


@pytest.mark.parametrize(
    "finish,reason", [("length", "OUTPUT_LIMIT"), ("content_filter", "CONTENT_FILTER")]
)
def test_t26_incomplete_output_keeps_receipt_and_usage_without_replaying_partial_text(
    kernel, tmp_path, finish, reason
):
    async def handler(req):
        if b"Reply with exactly OK" in req.content:
            return httpx.Response(200, content=data(frames()))
        return httpx.Response(200, content=data(frames("Incomplete sentence", finish=finish)))

    k = kernel
    actor, seen, person, route, _ = prepare(k, tmp_path, callback=handler)
    thread = start(k, actor, person)
    work = send(k, actor, thread, route, "long answer")
    result = perform(k, work)
    assert result["state"] == "failed" and result["reason"] == reason
    assert result["input_tokens"] == 10 and result["output_tokens"] == 2 and result["receipt"]
    assert "answer" not in k.row("turns", work)["meta"]
    assert "partial" not in k.row("turns", work)["meta"]
    assert perform(k, work) == result and len(seen) == 2
    second = send(k, actor, thread, route, "new question")
    perform(k, second)
    assert "Incomplete sentence" not in str(seen[-1])
    assert "long answer" not in str(seen[-1])


def test_t25_t27_pairing_instructions_select_only_the_current_local_instance(tmp_path):
    from scripts.local import pairing_command

    base = ROOT / ".local"
    assert pairing_command(base / "m4") == "scripts/m4 issue"
    assert pairing_command(base / "m3") == "scripts/m3 issue"
    assert pairing_command(base) == "scripts/closure issue"
    assert "CLOSURE_HOME" in pairing_command(tmp_path / "m4")


def test_t27_real_service_and_postgres_restart_preserves_offline_draft():
    with tempfile.TemporaryDirectory(prefix="m4-", dir="/tmp") as home:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        env = dict(
            PATH=os.environ["PATH"],
            HOME=os.environ["HOME"],
            CLOSURE_ORIGIN=origin,
            CLOSURE_HOME=home,
            CLOSURE_PG_BINDIR=str(_pg_bin()),
            CLOSURE_M3="1",
            CLOSURE_M4="1",
            PYTHONPATH="backend:.",
        )
        draft = dict(text="Only on this Mac", attachment=file())
        for attempt in range(2):
            with server(env, [sys.executable, "scripts/local.py"]):
                ticket = subprocess.check_output(
                    [str(ROOT / "scripts/closure"), "issue"], cwd=ROOT, env=env, text=True
                ).strip()
                client = Client(origin)
                try:
                    session = client.pair(ticket)
                    restored = Client(origin)
                    try:
                        restored.restore(session)
                        assert restored.status()["data"]["m4"]
                    finally:
                        restored.close()
                    assert client.get("dialogue/gateway") == {"enabled": False}
                    if not attempt:
                        identity = client.command(
                            "identity.create", dict(name="A", role="Research", coordinator=True)
                        )["resource"]["id"]
                        thread = client.command(
                            "conversation.open",
                            dict(identity_id=identity, space_id=None, max_calls=2, max_micro_usd=10000),
                        )["resource"]["id"]
                        client.command(
                            "conversation.draft",
                            dict(identity_id=identity, conversation_id=thread, **draft),
                            1,
                        )
                    saved = client.get(f"identities/{identity}/conversations/{thread}")
                    assert saved["draft"] == draft and saved["items"] == []
                    assert client.resources("projects") == client.resources("turns") == []
                    assert draft["text"] not in str(client.get("snapshot"))
                finally:
                    client.close()
            assert not (Path(home) / "development-pg/postmaster.pid").exists()
