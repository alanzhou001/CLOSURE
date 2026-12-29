"""Private Unix socket for bootstrap and local administrative operations."""

import asyncio
import json
import socket
from contextlib import asynccontextmanager
from pathlib import Path

from .core import DomainError, digest, require
from .service import home, origin


def control(action, **args):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(200 if action == "probe" else 60)
        s.connect(str(home() / "control.sock"))
        s.sendall(json.dumps(dict(action=action, origin=origin(), **args)).encode() + b"\n")
        result = json.loads(s.makefile("rb").readline())
    if "error" in result:
        raise ValueError(result["error"])
    return result["result"]


def handle(k, p):
    from . import runner

    action = p["action"]
    require(p["origin"] == k.settings.origin, "ORIGIN_DENIED")
    if action == "issue":
        return k.pairing()
    actor = k.authenticate(p.get("session", ""))
    require(actor["role"] == "O", "SCOPE_DENIED")
    k.atomic(lambda tx: None, actor)
    if action in ("m3-status", "brief", "policy", "replay", "outbox-retry"):
        from .operations import admin

        return k.atomic(lambda tx: admin(tx, p), actor)
    if action == "probe":
        from .live import probe

        return probe(k, actor, p["runtime"])
    if action == "m2-status":
        from .stages import status

        return k.atomic(status, actor)
    if action == "mcp-read":
        from .mcp_pilot import run_reader

        return run_reader(k, actor, p["edition"])
    if action == "attach":
        return runner.attach(k, p["worker"], p["gateway"])
    if action == "tick":
        return runner.tick(k, p["until_idle"])
    if action == "receiver":
        from .simulator import Receiver

        receiver = Receiver(k.settings.receiver)
        return {r["id"]: receiver.receipts(r["id"]) for r in k.rows("effects")}
    if action == "backup":
        from . import backup

        return str(
            backup.save(
                k, actor, Path(p["destination"]), recovery=k.rows("system")[0]["data"]["phase"] == "M3"
            )
        )
    if action == "export":
        from . import export

        def validate(tx):
            row = tx.c.exec_driver_sql(
                """SELECT as_of,query_hash FROM views WHERE id=%s AND session_id=%s AND epoch=%s AND expires_at>%s""",
                (p["view_id"], tx.session_id, tx.system["meta"]["auth_epoch"], tx.now),
            ).first()
            require(row and row[0] == p["cursor"], "CURSOR_EXPIRED")
            scope = {} if len(p["projects"]) != 1 else {"project_id": p["projects"][0]}
            require(row[1] == digest(scope), "SCOPE_DENIED")

        k.atomic(validate, actor)
        return str(
            export.write(
                k,
                actor,
                p["projects"],
                Path(p["destination"]),
                as_of_cursor=p["cursor"],
                mode=p.get("mode", "simulated"),
                validate_view=validate,
            )
        )
    raise ValueError("Unsupported command")


def lifecycle(kernel, auto, *, observed=None):
    lock = asyncio.Lock()
    ready = asyncio.Event()

    async def connection(reader, writer):
        try:
            p = json.loads(await asyncio.wait_for(reader.readline(), 10))
            if auto and p.get("action") == "tick":
                await asyncio.wait_for(ready.wait(), 30)
            async with lock:
                value = await asyncio.to_thread(handle, kernel, p)
            result = {"result": value}
        except DomainError as err:
            result = {"error": err.code}
        except Exception as err:
            result = {"error": type(err).__name__}
        writer.write(json.dumps(result).encode() + b"\n")
        await writer.drain()
        writer.close()

    async def poll():
        import logging

        from . import runner

        from .healthlog import mark, backoff
        from urllib.parse import urlparse

        active = False
        failures = 0
        while True:
            await asyncio.sleep(1 if active else 0.05)
            try:
                async with lock:
                    if not active:
                        _, probe = await asyncio.wait_for(
                            asyncio.open_connection("127.0.0.1", urlparse(kernel.settings.origin).port), 3
                        )
                        probe.close()
                        await probe.wait_closed()
                        mark("api_ready")
                    await asyncio.to_thread(runner.tick, kernel, boot=not active)
                    if observed is not None:
                        observed()
                    if not active:
                        mark("poll_ready")
                    ready.set()
                    active = True
                    failures = 0
            except Exception as e:
                logging.warning("Tick failed (%s), backing off", type(e).__name__)
                delay = backoff(failures)
                mark("poll_backoff", delay)
                ready.clear()
                active = False
                failures += 1
                await asyncio.sleep(delay)

    @asynccontextmanager
    async def lifespan(app):
        import fcntl

        with (home() / "instance.lock").open("a") as guard:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if kernel.settings.m4:
                from .dialogue import recover

                await asyncio.to_thread(kernel.atomic, recover)
            path = home() / "control.sock"
            if path.is_socket():
                path.unlink()
            server = await asyncio.start_unix_server(connection, path=str(path))
            path.chmod(0o600)
            work = asyncio.create_task(poll()) if auto else None
            async with server:
                try:
                    yield
                finally:
                    if work:
                        work.cancel()
                        await asyncio.gather(work, return_exceptions=True)
                    pending = list(app.state.dialogue_tasks)
                    for task in pending:
                        task.cancel()
                    await asyncio.gather(*pending, return_exceptions=True)
                    path.unlink(missing_ok=True)
                    kernel.engine.dispose()

    return lifespan
