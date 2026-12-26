"""Public fixtures shared by the offline integration checks and the explicit live drill."""

import json
import socket
import time
from contextlib import contextmanager
from threading import Thread
import uvicorn
from closure import gateway, live, knowledge, runner, verification
from closure.api import create_app
from closure.client import Client
from closure.core import GLOBAL, require, digest
from tests.support import world, worker, task
from tests.test_domain_transactions import accepted
from tests.test_m2_gateway import registered


@contextmanager
def loopback(k):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        k.settings.origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(
            uvicorn.Config(create_app(k), access_log=False, log_level="critical", ws="none")
        )
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if server.started:
                    break
                time.sleep(0.01)
            require(server.started, "DEPENDENCY_UNAVAILABLE")
            yield
        finally:
            server.should_exit = True
            thread.join(5)


def model_check(k):
    w = world(k)
    runtime = registered(k, w, "gateway.json", "runtime")
    models = {n: registered(k, w, "api." + n, "model") for n in gateway.MODELS}
    live.probe(k, k.owner, runtime)
    matches = k.row("capabilities", runtime)["meta"]["matches"]
    result = {
        n: dict(
            model=gateway.MODELS[n],
            **{field: matches[mid][field] for field in ("available", "reason", "tool_calls")},
        )
        for n, mid in models.items()
    }
    k.command(
        "budget.configure",
        dict(
            mode="live",
            unit="calls",
            scope=dict(kind="global", id=GLOBAL),
            limit_amount=8,
            parent_id=None,
            account_id=None,
        ),
    )
    agents = {
        n: live.agent(k.command, w.project, w.spec, runtime, [mid], n)
        for n, mid in models.items()
        if matches[mid]["available"]
    }
    for n, agent in agents.items():
        result[n]["calculation"] = calculation(k, w, runtime, agent, "v1", n)
    return result, dict(project=w.project, runtime=runtime, agents=agents)


def calculation(k, w, runtime, agent, edition, name):
    started = time.monotonic()
    _, source = accepted(k, w.project, edition)
    w.runtime = runtime
    w.worker, w.w, w.worker_token = worker(k, w.project, runtime)
    ident = w.graph(
        [
            task(
                name,
                criteria=["计算正确"],
                assigned_agent_id=agent,
                required_inputs=[source],
                max_attempts=1,
            )
        ]
    )[name]
    scheduled = w.schedule()
    require(len(scheduled) == 1 and scheduled[0]["data"]["task_id"] == ident, "DEPENDENCY_UNAVAILABLE")
    with loopback(k):
        client = Client(k.settings.origin, w.worker_token)
        try:
            receipt = runner.perform(k, client, [runtime])
        finally:
            client.close()
    k.atomic(lambda tx: verification.autocheck(tx, w.project))
    status = k.row("tasks", ident)["data"]["state"]
    values = None
    if receipt["outputs"]:
        raw = k.atomic(lambda tx: knowledge.content(tx, **receipt["outputs"][0]), k.owner)
        values = json.loads(raw)
    return dict(
        edition=edition,
        task=digest(ident),
        run=digest(receipt["run_id"]),
        status=status,
        values=values,
        seconds=round(time.monotonic() - started, 3),
    )
