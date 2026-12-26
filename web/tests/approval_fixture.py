"""T14/F08. Real local Worker proposals and a trusted simulator fault. Owner actions stay in Chrome."""

import json
import os
import re
import sys
from contextlib import closing

from closure import budget, decision, effects
from closure.client import Client
from closure.service import open_kernel

from tests.support import task, worker
from tests.test_runtime_effects import prepare


def claim(k, token, runtime):
    with closing(Client(k.settings.origin, token)) as client:
        lease = client.post("worker/claim", {"runtime_ids": [runtime]})["lease"]
        exchange = client.post("worker/exchange", {"claim_id": lease["claim_id"]})
        return Client(k.settings.origin, exchange["run_token"])


def pending(k):
    assert not k.rows("projects")
    world, _, copy = prepare(k)
    original = k.rows("tasks")[0]["data"]
    world.graph(
        [
            task(
                "delivery",
                required_inputs=original["required_inputs"],
                required_tool_ids=original["required_tool_ids"],
            )
        ]
    )
    assert len(world.schedule()) == 2
    for _ in range(2):
        with closing(claim(k, world.worker_token, world.runtime)) as client:
            lease = client.get("worker/lease")
            assert lease["segment_kind"] == "work"
            run = lease["run_id"]
            slot = "withdraw" if lease["objective"] == "test" else "delivery"
            action = copy | {"target": copy["target"] | {"slot": slot}}
            charge = k.atomic(lambda tx, run=run: budget.begin(tx, run, "proposal"))
            k.atomic(lambda tx, charge=charge: budget.settle(tx, charge, 1))
            client.post(
                "worker/effect", {"run_id": run, "fence": lease["fence"], "action": action, "slot": slot}
            )
    assert [a["data"]["status"] for a in k.rows("approvals")] == ["pending", "pending"]


def dispatch(k):
    [project] = k.rows("projects")
    [runtime] = [r for r in k.rows("capabilities") if r["data"]["kind"] == "runtime"]
    _, _, token = worker(k, project["id"], runtime["id"], gateway=True)
    [run] = k.atomic(decision.schedule)
    assert run["data"]["segment_kind"] == "dispatch"
    with closing(claim(k, token, runtime["id"])) as client:
        lease = client.get("worker/lease")
        assert lease["run_id"] == run["id"] and lease["actions"][0]["slot"] == "delivery"
        assert effects.dispatch(k, run["id"], "lost_receipt")["state"] == "unknown"


def audit(k):
    rows = []
    for event in k.events():
        if event["type"] not in ("approval.changed", "approval.consumed", "run.reconciled"):
            continue
        rows.append(
            {
                "seq": event["seq"],
                "type": event["type"],
                "actor": event["actor"]["kind"],
                "state": event["payload"]["state"],
            }
        )
    return rows


if __name__ == "__main__":
    if (
        os.environ.get("CLOSURE_E2E") != "1"
        or not re.fullmatch("e2e_[0-9a-f]{32}", os.environ.get("CLOSURE_SCHEMA", ""))
        or os.environ.get("CLOSURE_URL") != os.environ.get("CLOSURE_TEST_URL")
    ):
        raise SystemExit("Use only in an isolated web/scripts/e2e.py test")
    kernel = open_kernel()
    try:
        result = {"pending": pending, "dispatch": dispatch, "audit": audit}[sys.argv[1]](kernel)
        print(json.dumps(result))
    finally:
        kernel.engine.dispose()
