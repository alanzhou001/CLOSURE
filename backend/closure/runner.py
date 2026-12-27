"""One local deterministic Worker and a separate trusted meter, driven by bounded ticks."""

import base64
import csv
import json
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
    if "计算正确" in lease["criteria"]:
        source = verify(next(s for s in inputs if s["kind"] == "knowledge_version"))
        records = csv.DictReader(StringIO(source.decode("utf-8")))
        if records.fieldnames != ["x"]:
            raise ValueError("Expected column x")
        xs = [int(row["x"]) for row in records]
        if not xs:
            raise ValueError("Empty input")
        data = dict(n=len(xs), sum=sum(xs), mean=round(sum(xs) / len(xs) + offset, 1))
        return "application/json", json.dumps(data, separators=(",", ":")).encode()
    if "报告可追溯" in lease["criteria"]:
        obj = json.loads(verify(next(s for s in inputs if s["kind"] == "artifact")))
        return "text/plain", f"n={obj['n']}, mean={obj['mean']:.1f}\n".encode()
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

        live_mode = kernel.row("capabilities", lease["runtime_id"])["data"]["mode"] == "live"
        charge = (
            None
            if live_mode
            else kernel.atomic(lambda tx: budget.begin(tx, run_id, "deterministic-call"))
        )
        args = dict(run_id=run_id, fence=lease["fence"])
        if lease["segment_kind"] == "work" and lease["required_tool_ids"]:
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
        refs = []
        try:
            if lease["required_tool_ids"] and (
                lease["segment_kind"] != "resume"
                or not lease["actions"]
                or not all(a["state"] == "confirmed" for a in lease["actions"])
            ):
                raise ValueError("Missing tool result")
            if live_mode:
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


def tick(kernel, until_idle=False, *, boot=False):
    from .healthlog import mark
    from .service import home

    performed = []
    for _ in range(100 if until_idle else 1):

        def cycle(tx):
            delivery.trim(tx)
            delivery.flush(tx)
            execution.sweep(tx)
            if tx.system["data"]["paused"]:
                return False
            verification.autocheck(tx)
            from . import schedule, operations

            schedule.fire(tx)
            operations.daily(tx)
            decision.schedule(tx)
            planning.poll(tx)
            return any(r["data"]["state"] == "queued" for r in tx.all("runs"))

        queued = kernel.atomic(cycle)
        if boot:
            mark("scheduler_checked")
        if not queued:
            break
        done = False
        for w in kernel.rows("workers"):
            path = home() / ("worker-" + w["id"])
            if not path.exists() or not w["data"]["enabled"]:
                continue
            client = Client(kernel.settings.origin, path.read_text())
            try:
                mark("worker_claim")
                result = perform(kernel, client, w["data"]["runtime_ids"])
            finally:
                client.close()
            if result:
                performed.append(result)
                done = True
        if not done:
            break
    return dict(segments=performed)
