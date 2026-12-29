"""Archived 1.5 controller only. Create a signed work product and private draft."""

import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path.cwd()))
sys.path.insert(0, str(Path.cwd() / "backend"))
import pytest
from closure import runner
from closure.contract import VERSION
from closure.db import connect, migrate
from closure.kernel import Kernel, Settings
from tests.test_api import pair
from tests.test_m4_dialogue import start
from tests.test_teamwork import approve, decide, fixture, loopback, propose, read


def main(root, schema):
    assert VERSION == "1.5.0" and schema.startswith("t24_")
    engine = connect(os.environ["CLOSURE_TEST_URL"], schema)
    try:
        migrate(engine)
        k = Kernel(engine, Settings(root / "files", root / "receiver", m4=True))
        with pytest.MonkeyPatch.context() as mp:
            a, requests, people = fixture(k, root, mp)
            thread = start(k, a, people[0])
            k.command(
                "conversation.draft",
                thread | dict(text="Private draft with no delegation", attachment=None),
                1,
                a,
            )
            q = propose(k, a)
            approve(k, a, q)
            with loopback(k):
                runner.tick(k, True)
            decide(k, a, read(k, a, q["intake_id"])["delivery"])
            assert len(requests) == 6
        with pair(k) as c:
            assert c.get("snapshot").status_code == 200
    finally:
        engine.dispose()


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2])
