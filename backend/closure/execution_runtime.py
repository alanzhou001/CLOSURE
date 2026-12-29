"""Runtime SPI for authorized, model-backed work.

The business Worker retains a short lease. Only this controller has a
Kernel and access to the managed gateway. No provider key is passed to a
worker, CLI, browser, tool subprocess, message, or stored task artifact.
"""

import asyncio
from hashlib import sha256
import time
from typing import Protocol

from . import chat_gateway, crew_tools as tools, dialogue, execution, model_access, teamwork
from .core import digest, parse, require, stamp, uid


class Runtime(Protocol):
    def probe(self): ...
    def start(self, messages, step): ...
    def stream(self, work, messages): ...
    def cancel(self): ...
    def recover(self): ...
    def usage(self): ...


def current(tx, row):
    d, m = row["data"], row["meta"]
    require(tx.actor["role"] == "K", "SCOPE_DENIED")
    run = tx.get("runs", d["run_id"])
    execution.validate(tx, run)
    require(
        run["data"]["fence"] == m["fence"]
        and run["meta"]["work_id"] == d["application_id"]
        and run["meta"]["route_id"] == d["connection_id"]
        and run["meta"]["mode"] == "managed"
        and row["id"] in run["meta"]["turn_ids"],
        "SCOPE_DENIED",
    )
    return tx.get("connections", d["connection_id"])


def convert(tx, row):
    d = row["data"]
    run = tx.get("runs", d["run_id"])
    task_id = run["data"]["task_id"]
    app = tx.get("applications", d["application_id"])
    held = app["meta"]["holds"][task_id]
    charge = d["ceiling_micro_usd"]
    require(
        held["calls"] > 0 and held["micro"] >= charge and held["connection_id"] == d["connection_id"],
        "BUDGET_EXCEEDED",
    )
    model_access.capacity(tx, tx.get("connections", d["connection_id"]), reservation=task_id)
    held["calls"] -= 1
    held["micro"] -= charge
    tx.touch(app)


def end(tx, row, status):
    """A missing receipt/usage never implies zero, never triggers failover."""
    d = row["data"]
    app = tx.get("applications", d["application_id"])
    if (
        status != "confirmed"
        or not d["receipt"]
        or d["input_tokens"] is None
        or d["output_tokens"] is None
    ):
        tx.touch(app)["meta"]["uncertain"] = True
    tx.touch(app)


class ManagedRuntime:
    def __init__(self, kernel, lease):
        self.kernel = kernel
        self.run = lease["run_id"]
        self.fence = lease["fence"]

    def _atomic(self, operation):
        def checked(tx):
            run = tx.get("runs", self.run)
            require(
                run["meta"].get("mode") == "managed" and run["data"]["fence"] == self.fence, "LEASE_LOST"
            )
            execution.validate(tx, run)
            return operation(tx, run)

        return self.kernel.atomic(checked)

    def probe(self):
        def ready(tx, run):
            a = tx.get("tasks", run["data"]["task_id"])["meta"]["assignment"]["plan"]
            conn = tx.get("connections", a["connection_id"])
            dialogue.allowed(tx, conn, verified=True)
            return a

        plan = self._atomic(ready)
        if plan["route"] == "backup":
            response = self.call(chat_gateway.PROBE, "reprobe")
            require(response.strip().upper() == "OK", "SCOPE_DENIED", "备用模型重新探测未通过。")
        return plan

    def start(self, messages, step):
        def enqueue(tx, run):
            task = tx.get("tasks", run["data"]["task_id"])
            app = teamwork.scope(tx, task)
            a = task["meta"]["assignment"]["plan"]
            sequence = (["reprobe"] if a["route"] == "backup" else []) + (
                ["host"] if a["method"] in ("patch", "inspect") else ["request", "report"]
            )
            if task["meta"].get("release_child"):
                sequence = ["delegate"]
            turns = tx.private(run)["meta"].setdefault("turn_ids", [])
            require(
                len(turns) < len(sequence)
                and sequence[len(turns)] == step
                and all(tx.get("turns", k)["data"]["state"] == "completed" for k in turns)
                and not app["meta"].get("uncertain"),
                "INVALID_TRANSITION",
            )
            conn = tx.get("connections", a["connection_id"])
            gate = dialogue.allowed(tx, conn, verified=True, report=step == "report")
            payload = gate.request(messages)
            gate.validate(payload)
            d = conn["data"]
            row = tx.add(
                "turns",
                dict(
                    connection_id=conn["id"],
                    connection_version=conn["version"],
                    conversation_id=None,
                    provider=d["provider"],
                    model=d["model"],
                    account=d["account"],
                    purpose="execution",
                    state="queued",
                    reason=None,
                    started_at=stamp(tx.now),
                    ended_at=None,
                    request_digest=digest(payload),
                    receipt=None,
                    ceiling_micro_usd=d["ceiling_micro_usd"],
                    actual_micro_usd=None,
                    input_tokens=None,
                    output_tokens=None,
                    dispatched=False,
                    application_id=app["id"],
                    run_id=self.run,
                ),
                dict(
                    owner_id=app["meta"]["owner_id"],
                    epoch=tx.system["data"]["execution_epoch"],
                    input_price=d["input_price"],
                    output_price=d["output_price"],
                    account_version=app["meta"]["work"]["account_version"],
                    step=step,
                    fence=self.fence,
                ),
            )
            if step in ("host", "report"):
                for msg in app["meta"]["inbox"]:
                    if msg["run_id"] == run["id"] and not msg["accepted_at"]:
                        msg["accepted_at"] = stamp(tx.now)
                        tx.touch(app)
            turns.append(row["id"])
            return row["id"]

        return self._atomic(enqueue)

    def stream(self, work, messages):
        asyncio.run(dialogue.execute(self.kernel, work, approved=messages))

        def read(tx, run):
            row = tx.get("turns", work)
            require(
                row["data"]["state"] == "completed"
                and row["data"]["receipt"]
                and not tx.get("applications", run["meta"]["work_id"])["meta"].get("uncertain"),
                "DEPENDENCY_UNAVAILABLE",
                "模型调用中断、缺少用量或未能核对回执。",
            )
            require(row["data"]["run_id"] == run["id"], "SCOPE_DENIED")
            return row["meta"]["answer"]

        return self._atomic(read)

    def call(self, messages, step):
        return self.stream(self.start(messages, step), messages)

    def cancel(self):
        def cancel_run(tx, run):
            for wid in run["meta"].get("turn_ids", []):
                row = tx.get("turns", wid)
                if row["data"]["state"] in dialogue.ACTIVE:
                    dialogue.cancel(tx, row)
            execution.stop(tx, run, "CANCELLED")

        return self._atomic(cancel_run)

    def recover(self):
        """Inspect durable receipts only. No implicit resubmission."""

        def state(tx):
            run = tx.get("runs", self.run)
            require(
                run["data"]["fence"] == self.fence and run["meta"].get("mode") == "managed", "LEASE_LOST"
            )
            return dict(
                state=run["data"]["state"],
                receipt=run["meta"].get("tool_receipt"),
                output=run["meta"].get("signed_output"),
                turns=[tx.get("turns", key)["data"] for key in run["meta"].get("turn_ids", [])],
            )

        return self.kernel.atomic(state)

    def usage(self):
        return [
            {
                k: t[k]
                for k in (
                    "input_tokens",
                    "output_tokens",
                    "actual_micro_usd",
                    "ceiling_micro_usd",
                    "receipt",
                )
            }
            for t in self.recover()["turns"]
        ]

    def run_task(self, heartbeat):
        started = time.monotonic()
        a = self.probe()
        from .limited_delegation import request as delegated

        if allowed := self._atomic(delegated):
            prompt = (
                "Issue the one approved delegation. Return just the exact JSON object under allowed. "
                "No other arguments or extra work."
            )
            choices = dict(allowed=allowed[0])
            if len(allowed) > 1:
                prompt = (
                    "Choose one exact JSON object for the approved step. For a calculation that "
                    "benefits from a separate, narrower tool context choose team.spawn. For simple "
                    "work that needs no extra context choose team.self. Both use the same quota "
                    "and seat, with no parallel speedup. Output the single chosen object only."
                )
                choices["alternative"] = allowed[1]
            instruction = [
                dict(role="system", content=prompt),
                dict(role="user", content=tools.compact(choices)),
            ]
            return None, tools.select_authorized(self.call(instruction, "delegate"), choices)
        context = self._atomic(lambda tx, run: teamwork.inputs(tx, run))
        method = a["method"]
        policy, source, inbox = context["policy"], context["source"], context["inbox"]
        objective, feedback = context["objective"], context["feedback"]
        mcp = None
        if method in ("patch", "inspect"):
            from .engineering import invoke

            request, result, report, elapsed = invoke(self, context, heartbeat)
            nonce = uid()
            receipt = tools.tool_digest(request, result, nonce)
            report["receipt"] = receipt
        else:
            first = tools.request_messages(method, policy, objective, source, inbox, feedback)
            expected = tools.tool_request(method, policy, source, inbox)
            request = tools.select_authorized(self.call(first, "request"), {"allowed": expected})
            heartbeat()
            # Validate the capability, selector, snapshot and lease again at use.
            require(self._atomic(lambda tx, run: teamwork.inputs(tx, run)) == context, "SNAPSHOT_STALE")
            begin = time.monotonic()
            records = None
            if method in ("compare", "study"):
                from . import mcp_adapter

                require(request == tools.tool_request(method, policy, source, inbox), "SCOPE_DENIED")

                def gate(_stage, sha):
                    require(
                        sha == sha256(source.encode()).hexdigest()
                        and self._atomic(lambda tx, run: teamwork.inputs(tx, run)) == context,
                        "SNAPSHOT_STALE",
                    )

                try:
                    records, mcp = mcp_adapter.read_snapshot(source, authorize=gate)
                except mcp_adapter.MCPError:
                    require(False, "DEPENDENCY_UNAVAILABLE", "只读 MCP 未能核对输入。")
            result, anchor = tools.run(request, method, policy, source, inbox, records=records)
            elapsed = round((time.monotonic() - begin) * 1000000)
            nonce = uid()
            receipt = tools.tool_digest(request, result, nonce)
            last = tools.finding_messages(method, objective, result, anchor, receipt, feedback)
            report = tools.unpack(self.call(last, "report"))
        from pathlib import Path
        from tempfile import TemporaryDirectory

        # One private staging directory per lease. Peer outputs are only
        # accessible as projected, independently verified dependencies.
        with TemporaryDirectory(prefix="closure-work-") as directory:
            target = Path(directory) / "candidate.json"
            with target.open("xb") as f:
                f.write(tools.artifact(method, report, receipt, result))
            body = target.read_bytes()
            workspace = digest([self.run, self.fence, target.parent.name])

        def seal(tx, run):
            require(
                "signed_output" not in run["meta"] and teamwork.inputs(tx, run) == context,
                "SNAPSHOT_STALE",
            )
            tx.private(run)["meta"].update(
                workspace=workspace,
                mcp=mcp,
                tool_receipt=receipt,
                tool_nonce=nonce,
                tool_digest=digest(request),
                evidence_digest=digest(result),
                tool_us=elapsed,
                signed_output=sha256(body).hexdigest(),
                service_ms=max(1, round(1000 * (time.monotonic() - started))),
                queue_ms=max(
                    0,
                    round(
                        (
                            parse(run["meta"]["started_at"]) - parse(run["meta"]["ready_since"])
                        ).total_seconds()
                        * 1000
                    ),
                ),
            )

        self._atomic(seal)
        return "application/json", body
