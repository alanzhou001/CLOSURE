"""Generate a real 1.1.1 database and independently inspect its backup.

This script runs in a separate interpreter with the pinned *old* source tree.
Only synthetic data and a fresh PostgreSQL namespace created by T24 are used.
"""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))
sys.path.insert(0, str(Path.cwd() / "backend"))

from closure import backup, budget, execution, verification
from closure.contract import API
from closure.db import connect, migrate
from closure.kernel import Kernel, Settings
from tests.support import task, world
from tests.test_domain_transactions import deliver, other_world


def seed(root, source_name, readback_name):
    assert API["info"]["version"] == "1.1.1"
    url = os.environ["CLOSURE_TEST_URL"]
    source = connect(url, source_name)
    target = connect(url, readback_name)
    try:
        migrate(source)
        migrate(target)
        k = Kernel(source, Settings(root / "old-files", root / "unused"))
        w = world(k)
        w.graph([task("first")])
        deliver(k, w, b"accepted before upgrade", "text/plain")
        assert k.atomic(verification.autocheck) == 1
        other = other_world(k, w, name=w.spec["name"])
        other.graph([task("second")])
        [run] = other.schedule()
        _, actor = other.claim()
        charge = k.atomic(lambda tx: budget.begin(tx, run["id"], "awaiting-bill"))
        k.atomic(lambda tx: budget.settle(tx, charge, None))
        k.atomic(lambda tx: execution.stop(tx, tx.get("runs", run["id"]), "unknown-meter"))
        ticket = k.pair(k.pairing())
        owner = k.authenticate(ticket)
        k.command("system.pause", {"paused": True, "reason": "Upgrade"}, actor=owner)
        file = backup.save(k, owner, root / "old-backup", recovery=True)
        manifest = backup.readback(file, target, root / "old-copy")
        assert manifest["schema"] == "0002"
        tokens = [ticket, w.worker_token, k.pairing()]
        # The child passes the synthetic tickets only to its parent, never to evidence.
        print(json.dumps([tokens, actor["run_id"], manifest["cursor"]]))
    finally:
        source.dispose()
        target.dispose()


if __name__ == "__main__":
    seed(Path(sys.argv[1]), *sys.argv[2:])
