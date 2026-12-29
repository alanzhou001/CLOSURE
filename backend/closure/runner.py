"""Leased workers for local, pilot and owner-approved heterogeneous runtimes."""

import base64
import csv
import json
from concurrent.futures import ThreadPoolExecutor

import httpx
from decimal import Decimal
from hashlib import sha256
from io import StringIO

from . import budget, decision, delivery, effects, execution, planning, verification
from .client import Client, private_write
from .core import uid, DomainError


def author(lease, context, read, *, offset=0):
    """The runtime receives only a closed lease and a capability-limited reader."""

    def verify(proof):
        data = read(proof)
        if sha256(data).hexdigest() != proof["sha256"]:
            raise ValueError("Evidence mismatch")
        return data

    inputs = context["input_evidence"]
    if "文本计数正确" in lease["criteria"]:
        source = verify(
            next(s for s in inputs if any(ref["id"] == s["id"] for ref in lease["required_inputs"]))
        )
        content = source.decode("utf-8")
        return "application/json", json.dumps(
            dict(
                lines=len(content.splitlines()),
                characters=len(content),
                sha256=sha256(source).hexdigest(),
            ),
            separators=(",", ":"),
        ).encode()
    if "人工核对清单" in lease["criteria"]:
        return "text/plain", ("待人工核对，尚未完成\n☐ " + lease["objective"] + "\n").encode()
    if "计算正确" in lease["criteria"]:
        source = verify(
            next((s for s in inputs if s["kind"] == "knowledge_version"), None)
            or next(s for s in inputs if any(ref["id"] == s["id"] for ref in lease["required_inputs"]))
        )
        records = csv.DictReader(StringIO(source.decode("utf-8"), newline=""))
        if records.fieldnames != ["x"]:
            raise ValueError("Expected column x")
        xs = [int(row["x"]) for row in records]
        if not xs:
            raise ValueError("Empty input")
        mean = (Decimal(sum(xs)) / len(xs) + Decimal(str(offset))).quantize(Decimal("0.1"))
        return "application/json", ('{"n":%d,"sum":%d,"mean":%s}' % (len(xs), sum(xs), mean)).encode()
    detailed = verification.DETAILED_REPORT in lease["criteria"]
    if detailed or "报告可追溯" in lease["criteria"]:
        obj = json.loads(verify(next(s for s in inputs if s["kind"] == "artifact")), parse_float=Decimal)
        total = f", sum={obj['sum']}" if detailed else ""
        return "text/plain", f"n={obj['n']}{total}, mean={obj['mean']:.1f}\n".encode()
    if lease["criteria"] == ["artifact.nonempty"]:
        return "text/plain", ("simulated: " + lease["objective"] + "\n").encode()
    raise ValueError("Unknown local task")


def attach(kernel, worker_id, gateway=False):
    from .service import home

    worker = kernel.row("workers", worker_id)
    material = kernel.pairing(worker_id, gateway)
    client = Client(kernel.settings.origin)
    try:
        pair = client.post("worker/bootstrap", dict(worker_id=worker_id, bootstrap_token=material))
    finally:
        client.close()
    private_write(home() / ("worker-" + worker["id"]), pair["worker_token"])
    return {"worker_id": worker_id, "gateway": gateway, "expires_at": pair["expires_at"]}


def perform(kernel, worker, runtimes, *, offset=0, drop_finish=False):
    origin = kernel.settings.origin
    claim = worker.post("worker/claim", dict(runtime_ids=runtimes))["lease"]
    if not claim:
        return None
    token = worker.post("worker/exchange", dict(claim_id=claim["claim_id"]))["run_token"]
    run = Client(origin, token)
    try:
        lease = run.get("worker/lease")
        run_id = lease["run_id"]
        if lease["segment_kind"] == "dispatch":
            effects.dispatch(kernel, run_id)
            return dict(run_id=run_id)
        ctx = run.get("worker/context/" + lease["snapshot_id"])

        def read(proof):
            return run.get("worker/evidence/" + proof["id"], kind=proof["kind"], version=proof["version"])

        mode = kernel.row("capabilities", lease["runtime_id"])["data"]["mode"]
        live_mode, managed = mode == "live", mode == "managed"
        charge = (
            None
            if live_mode
            else kernel.atomic(
                lambda tx: budget.begin(
                    tx, run_id, "managed-segment" if managed else "deterministic-call"
                )
            )
        )
        args = dict(run_id=run_id, fence=lease["fence"])
        if not managed and lease["segment_kind"] == "work" and lease["required_tool_ids"]:
            # This local registry only supports one deterministic proposal. An owner
            # must approve its exact bytes before a separate gateway can proceed.
            artifact = next((r for r in ctx["input_evidence"] if r["kind"] == "artifact"), None)
            tools = lease["binding"]["tool_bindings"]
            if artifact and len(tools) == 1:
                action = dict(
                    mode="simulated",
                    tool_id=tools[0]["tool_id"],
                    tool_revision=tools[0]["tool_revision"],
                    target={"namespace": "local-simulator", "slot": "destination"},
                    params=dict(artifact_version=artifact, copies=1),
                )
                kernel.atomic(lambda tx: budget.settle(tx, charge, 1))
                result = run.post("worker/effect", dict(args, slot="copy", action=action))
                return dict(run_id=run_id, charge_id=charge, proposal=result["resource"])

        def heartbeat():
            # Worker identity is rechecked by exchange. Renewal never resets a round.
            next_token = worker.post("worker/exchange", dict(claim_id=claim["claim_id"]))["run_token"]
            run.http.headers["Authorization"] = "Bearer " + next_token
            run.post("worker/heartbeat", args)

        refs = []
        try:
            if (
                not managed
                and lease["required_tool_ids"]
                and (
                    lease["segment_kind"] != "resume"
                    or not lease["actions"]
                    or not all(a["state"] == "confirmed" for a in lease["actions"])
                )
            ):
                raise ValueError("Missing tool result")
            if managed:
                from .execution_runtime import ManagedRuntime

                mime, data = ManagedRuntime(kernel, lease).run_task(heartbeat)
            elif live_mode:
                from .live import invoke

                mime, data = invoke(kernel, lease, ctx, read)
            else:
                mime, data = author(lease, ctx, read, offset=offset)
        except DomainError as exc:
            error = exc.code
        except (ValueError, StopIteration, KeyError, TypeError, OverflowError):
            error = "INVALID_INPUT"
        else:
            error = None
        finally:
            if charge:
                kernel.atomic(lambda tx: budget.settle(tx, charge, 1))
        if managed:
            heartbeat()
        if managed and error is None and mime is None:
            from .limited_delegation import release

            ident = kernel.atomic(lambda tx: release(tx, tx.get("runs", run_id), data))
            return dict(run_id=run_id, charge_id=charge, delegation_id=ident)
        if error is None:
            artifact = run.post(
                "worker/artifact", dict(args, mime=mime, data_base64=base64.b64encode(data).decode())
            )
            refs.append(dict(kind="artifact", id=artifact["id"], version=1))
        key = uid()
        payload = dict(
            args,
            result=dict(
                status="failed" if error else "succeeded",
                output_refs=refs,
                usage=[] if live_mode else [dict(unit="calls", amount=1)],
                error_code=error,
            ),
        )
        if drop_finish:
            # Do not consume the response body. The durable receipt is our only acknowledgement.
            with run.http.stream("POST", "worker/finish", headers={"Idempotency-Key": key}, json=payload):
                pass
        else:
            run.post("worker/finish", payload, key)
        receipt = worker.get("worker/receipts/" + key)
        return dict(run_id=run_id, charge_id=charge, receipt=receipt, outputs=refs)
    finally:
        run.close()


def bind_commission_workers(kernel):
    """Only the trusted scheduler binds approved local workers, after the approval committed."""
    from .service import home
    from .core import parse

    from .kernel import issue_worker

    def bind(tx):
        if tx.system["data"]["paused"] or tx.system["meta"].get("recovery_id"):
            return
        for w in tx.all("workers"):
            proposal = w["meta"].get("commission")
            if not proposal or not w["data"]["enabled"] or w["meta"].get("bound"):
                continue
            p = tx.get("proposals", proposal)
            if (
                p["data"]["state"] == "applied"
                and w["data"]["project_ids"] == [p["data"]["project_id"]]
                and w["data"]["trust_class"] == "business"
                and parse(w["data"]["expires_at"]) > tx.now
                and all(
                    tx.get("capabilities", i)["data"]["mode"]
                    == ("managed" if w["meta"].get("managed") else "simulated")
                    and (
                        not w["meta"].get("managed")
                        or tx.get("capabilities", i)["meta"].get("commission") == proposal
                    )
                    for i in w["data"]["runtime_ids"]
                )
            ):
                token = issue_worker(tx, w, gateway=False)["worker_token"]
                path = home() / ("worker-" + w["id"])
                # Publish before commit. A failed write rolls back issuance and the bound flag.
                # If commit fails, the token has no backing row; the next tick overwrites it.
                tx.guard(lambda path=path, token=token: private_write(path, token))

    kernel.atomic(bind)


def tick(kernel, until_idle=False, *, boot=False):
    from .healthlog import mark
    from .service import home

    performed = []
    if kernel.settings.m4:
        bind_commission_workers(kernel)
    for _ in range(100 if until_idle else 1):

        def cycle(tx):
            delivery.trim(tx)
            delivery.flush(tx)
            execution.sweep(tx)
            if tx.system["data"]["paused"]:
                return False
            if tx.settings.m4:
                from .proposals import expire_due

                expire_due(tx)
            verified = verification.autocheck(tx)
            from . import schedule, operations

            schedule.fire(tx)
            operations.daily(tx)
            decision.schedule(tx)
            if tx.settings.m4:
                from .followup import scan

                scan(tx)
            planning.poll(tx)
            if any(r["data"]["state"] == "queued" for r in tx.all("runs")):
                return True
            if (
                until_idle
                and verified
                and any(
                    j["data"]["state"] in ("waiting","assigned")
                    and tx.settings.verification_slots>0
                    and tx.get("tasks", j["data"]["request"]["task_id"])["meta"].get("work_id")
                    for j in tx.all("_verification_jobs")
                )
            ):
                return "drain"
            return False

        queued = kernel.atomic(cycle)
        if boot:
            mark("scheduler_checked")
        if queued == "drain":
            continue
        if not queued:
            break

        def serve(w):
            path = home() / ("worker-" + w["id"])
            if not path.exists() or not w["data"]["enabled"]:
                return None
            client = Client(kernel.settings.origin, path.read_text())
            try:
                mark("worker_claim")
                return perform(kernel, client, w["data"]["runtime_ids"])
            except httpx.HTTPStatusError as error:
                if w["meta"].get("managed") and error.response.status_code in (401, 403, 404, 409):
                    # Cancellations and superseded claims are fenced, never retried here.
                    return None
                raise
            finally:
                client.close()

        before = len(performed)
        pool = []
        ready = {r["data"]["runtime_id"] for r in kernel.rows("runs") if r["data"]["state"] == "queued"}
        for w in kernel.rows("workers"):
            if not ready.intersection(w["data"]["runtime_ids"]):
                continue
            if w["meta"].get("managed"):
                pool.append(w)
            elif result := serve(w):
                performed.append(result)
        if pool:
            with ThreadPoolExecutor(max_workers=min(len(pool), kernel.settings.global_slots)) as executor:
                performed.extend(result for result in executor.map(serve, pool) if result)
        if len(performed) == before:
            break
    return dict(segments=performed)
