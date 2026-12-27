"""Seed a private schema using an archived 1.2.0 release and its own mock transport."""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))
sys.path.insert(0, str(Path.cwd() / "backend"))

from closure.contract import VERSION
from closure.db import connect, migrate
from closure.kernel import Kernel, Settings
from tests.test_m4_dialogue import prepare, start, send, file, perform, version
from tests.test_api import pair


def main(root, schema):
    assert VERSION == "1.2.0" and schema.startswith("t24_")
    old = connect(os.environ["CLOSURE_TEST_URL"], schema)
    try:
        migrate(old)
        k = Kernel(old, Settings(root / "files", root / "receiver"))
        owner, calls, person, route, _ = prepare(k, root)
        scope = start(k, owner, person)
        work = send(k, owner, scope, route, "Prepare a table.", file())
        assert perform(k, work)["state"] == "completed" and len(calls) == 2
        k.command(
            "conversation.handoff",
            dict(**scope, source_turn_id=work, intent="Compare the groups."),
            version(k, scope),
            owner,
        )
        with pair(k) as client:
            assert client.get("snapshot").status_code == 200
    finally:
        old.dispose()


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2])
