"""Transport adapter for the pinned OpenAPI description. No public management backdoors."""

import asyncio
import json
import secrets

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from jsonschema import Draft202012Validator
from sqlalchemy.exc import OperationalError
from starlette.concurrency import run_in_threadpool

from . import effects, execution, knowledge, views
from .contract import API, M4_COOKIE, OWNER_COOKIE, ROOT, check, fmt
from .core import DomainError, fail, fingerprint, require, uid
from .kernel import validate

PREFIX = "/api/v1"
TOKEN = {
    "ownerSession": "O",
    "m4OwnerSession": "O",
    "workerToken": "W",
    "runToken": "R",
    "evidenceToken": "E",
}


def wire_text(value):
    if isinstance(value, str):
        require(chr(0) not in value, "BAD_REQUEST")
        value.encode("utf-8")
    elif isinstance(value, list):
        for item in value:
            wire_text(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            wire_text(key)
            wire_text(item)
    elif isinstance(value, float):
        from math import isfinite

        require(isfinite(value), "BAD_REQUEST")


def reject_duplicates(pairs):
    value = dict(pairs)
    require(len(pairs) == len(value), "BAD_REQUEST")
    return value


def parameters(request, op):
    query = request.query_params
    require(set(query) <= {p["name"] for p in op["parameters"] if p["in"] == "query"}, "BAD_REQUEST")
    q = {}
    for p in op["parameters"]:
        n, s = p["name"], p["schema"]
        source = {"header": request.headers, "path": request.path_params, "query": query}[p["in"]]
        if n not in source:
            require(not p["required"], "BAD_REQUEST")
            continue
        if p["in"] != "path":
            require(len(source.getlist(n)) == 1, "BAD_REQUEST")
        val = source[n]
        if s.get("type") == "integer":
            require(val.isascii() and val.isdigit() and len(val) < 18, "BAD_REQUEST")
            val = int(val)
        require(Draft202012Validator(s, format_checker=fmt).is_valid(val), "BAD_REQUEST")
        if p["in"] != "header" or n == "Last-Event-ID":
            q[n] = val
    return q


def identity(kernel, request, op):
    origin = request.headers.get("origin")
    if origin:
        require(origin == kernel.settings.origin, "ORIGIN_DENIED")
    if op["operationId"] == "pairOwner":
        require(origin == kernel.settings.origin, "ORIGIN_DENIED")
    if not op.get("security"):
        return None
    bearer = request.headers.get("authorization")
    # Loopback ports share the browser's cookie jar. Never fall back to the other instance.
    cookie = request.cookies.get(M4_COOKIE if kernel.settings.m4 else OWNER_COOKIE)
    if bearer:
        require(
            not any(name in request.cookies for name in (OWNER_COOKIE, M4_COOKIE))
            and bearer.startswith("Bearer ")
            and len(request.headers.getlist("authorization")) == 1,
            "INVALID_CREDENTIAL",
        )
        actor = kernel.authenticate(bearer[7:])
        require(actor["role"] in ("R", "W", "E"), "INVALID_CREDENTIAL")
    else:
        require(cookie, "INVALID_CREDENTIAL")
        actor = kernel.authenticate(cookie)
        require(actor["role"] == "O", "INVALID_CREDENTIAL")
        if request.method == "POST":
            require(origin == kernel.settings.origin, "ORIGIN_DENIED")
            require(
                secrets.compare_digest(
                    request.headers.get("x-csrf-token", "").encode(), csrf(actor).encode()
                ),
                "SCOPE_DENIED",
            )
    require(any(TOKEN.get(k) == actor["role"] for group in op["security"] for k in group), "SCOPE_DENIED")
    return actor


def csrf(actor):
    return fingerprint(actor["_hash"] + actor["csrf_seed"])


def read_events(kernel, actor, after):
    def batch(tx):
        floor = tx.c.exec_driver_sql("SELECT floor FROM control WHERE id=1").scalar_one()
        require(floor <= after <= tx.seq, "CURSOR_EXPIRED")
        return (
            tx.c.exec_driver_sql(
                "SELECT payload FROM events WHERE seq>%s ORDER BY seq LIMIT 200", (after,)
            )
            .scalars()
            .all()
        )

    return kernel.atomic(batch, actor)


async def sse(kernel, actor, after, events):
    try:
        while True:
            for event in events:
                after = event["seq"]
                yield f"id: {after}\nevent: {event['type']}\ndata: {json.dumps(event)}\n\n"
            if not events:
                yield ": heartbeat\n\n"
                await asyncio.sleep(1)
            events = await run_in_threadpool(read_events, kernel, actor, after)
    except (DomainError, OperationalError):
        return


def dispatch(kernel, request, op, q, body):
    name = op["operationId"]
    actor = identity(kernel, request, op)
    if name == "pairOwner":
        token = kernel.pair(body["pairing_token"])
        reply = Response(status_code=204)
        cookie = M4_COOKIE if kernel.settings.m4 else OWNER_COOKIE
        reply.set_cookie(cookie, token, path=PREFIX, httponly=True, samesite="strict")
        return reply
    if name == "bootstrapWorker":
        return kernel.pair(body["bootstrap_token"], body["worker_id"])
    if name == "streamEvents":
        after = q.get("Last-Event-ID", 0)
        return StreamingResponse(
            sse(kernel, actor, after, read_events(kernel, actor, after)), media_type="text/event-stream"
        )
    key = request.headers.get("idempotency-key")
    if name in ("previewCommand", "submitCommand"):
        return kernel.command(
            body["type"], body["payload"], body["expected_version"], actor, key, name == "previewCommand"
        )

    if name == "addNativeCredential":
        from .model_access import available

        def recheck():
            return kernel.atomic(lambda tx: available(tx), actor)

        return recheck().add(body["provider"], key, recheck)

    def invoke(tx):
        if name == "getPortfolio":
            from .overview import portfolio

            return portfolio(tx)
        if name == "getIntake":
            from .intakes import detail

            return detail(tx, **q)
        if name == "getPlanningQuote":
            from .planner_gateway import quote

            return quote(tx, **q)
        if name == "getModelDirectory":
            from .model_access import catalog

            return catalog(tx)
        if name == "getConversation":
            from .conversations import history

            return history(tx, **q)
        if name == "getDialogueGateway":
            from .dialogue import catalog

            return catalog(tx)
        if name == "getIdentityMaterials":
            from .identities import materials

            return materials(tx, **q)
        if name == "getCsrf":
            return dict(csrf_token=csrf(actor))
        if name in ("listResources", "getSnapshot"):
            return views.page(tx, q)
        if name == "getResource":
            return views.get(tx, q)
        if name == "importArtifact":
            return knowledge.upload(tx, body)
        if name == "getArtifactContent":
            row = tx.get("artifacts", q["id"])
            return knowledge.content(tx, "artifact", q["id"], row["version"])
        if name == "claimWorker":
            return execution.claim(tx, body)
        if name == "exchangeWorker":
            return execution.exchange(tx, body)
        if name == "getReceipt":
            row = tx.c.exec_driver_sql(
                "SELECT command_id,cursor FROM commands WHERE worker_id=%s AND key=%s",
                (actor["worker_id"], q["id"]),
            ).first()
            require(row, "NOT_FOUND")
            return dict(command_id=row[0], cursor=row[1], status="committed")
        run = tx.get("runs", actor["run_id"]) if actor["role"] == "R" else None
        if name == "readLease":
            return execution.lease(tx, run)
        if name == "heartbeatWorker":
            return execution.heartbeat(tx, run, body)
        if run:
            require(run["data"]["segment_kind"] != "dispatch", "SCOPE_DENIED")
        if name == "getContext":
            require(q["id"] == run["data"]["snapshot_id"], "NOT_FOUND")
            return knowledge.context(tx, run)
        if name == "getMessages":
            return views.page(tx, q, run)
        if name in ("getEvidence", "readReviewEvidence"):
            return knowledge.content(tx, run=run, **q)
        if name == "getWriteBaseline":
            return views.baseline(tx, run, q)
        if name == "artifactWorker":
            return knowledge.upload(tx, body, run)
        if name == "effectWorker":
            return effects.propose(tx, run, body)
        if name == "finishWorker":
            return execution.finish(tx, run, body)
        fail("FEATURE_DISABLED")

    if any(p["name"] == "Idempotency-Key" for p in op["parameters"]):
        return kernel.operation(
            name, body, invoke, actor, key, command_result=name in ("finishWorker", "effectWorker")
        )
    return kernel.atomic(invoke, actor)


def error_reply(exc):
    value = dict(
        code=exc.code,
        message=exc.message[:240],
        trace_id=uid(),
        retryable=exc.status in (429, 503),
        issues=exc.issues,
        current_version=exc.current_version,
    )
    return JSONResponse(
        check("Error", value), status_code=exc.status, headers={"Cache-Control": "no-store"}
    )


def route(kernel, op):
    async def handler(request: Request):
        try:
            q = parameters(request, op)
            body = None
            if "requestBody" in op:
                require(
                    request.headers.get("content-type", "").split(";")[0].strip() == "application/json",
                    "BAD_REQUEST",
                )
                buf = bytearray()
                async for chunk in request.stream():
                    buf.extend(chunk)
                    require(len(buf) <= 16 * 1024**2, "BAD_REQUEST")
                try:
                    body = json.loads(
                        buf.decode("utf-8"),
                        object_pairs_hook=reject_duplicates,
                        parse_constant=lambda _: fail("BAD_REQUEST"),
                    )
                    wire_text(body)
                except (ValueError, RecursionError):
                    fail("BAD_REQUEST")
                spec = op["requestBody"]["content"]["application/json"]["schema"]["$ref"].split("/")[-1]
                validate(spec, body)
            result = await run_in_threadpool(dispatch, kernel, request, op, q, body)
            if op["operationId"] == "submitCommand" and body["type"] in (
                "connection.probe",
                "turn.request",
                "intake.plan",
                "signal.consult",
            ):
                from .dialogue import execute

                tasks = request.app.state.dialogue_tasks
                task = asyncio.create_task(execute(kernel, result["resource"]["id"]))
                tasks.add(task)

                def finished(done):
                    tasks.discard(done)
                    if not done.cancelled() and done.exception() is not None:
                        import logging

                        logging.error("Dialogue interrupted. Check the reserved call at recovery.")

                task.add_done_callback(finished)
            if isinstance(result, bytes):
                result = Response(
                    result,
                    media_type="application/octet-stream",
                    headers={"Content-Disposition": "attachment"},
                )
            if not isinstance(result, Response):
                spec = op["responses"]["200"]["content"]["application/json"]["schema"]["$ref"].split("/")[
                    -1
                ]
                result = JSONResponse(check(spec, result))
            result.headers["Cache-Control"] = "no-store"
            result.headers["X-Content-Type-Options"] = "nosniff"
            return result
        except DomainError as exc:
            return error_reply(exc)
        except OperationalError:
            return error_reply(DomainError("DEPENDENCY_UNAVAILABLE"))

    return handler


def create_app(kernel):
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    app.state.dialogue_tasks = set()
    for path, ops in API["paths"].items():
        for method, op in ops.items():
            app.add_api_route(
                PREFIX + path, route(kernel, op), methods=[method.upper()], name=op["operationId"]
            )
    dist = ROOT / "web/dist"
    if dist.exists():
        app.mount("/", StaticFiles(directory=dist, html=True))
    return app
