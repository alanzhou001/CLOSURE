"""Create one application and one outstanding proposal with the archived 1.3 implementation."""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))
sys.path.insert(0, str(Path.cwd() / "backend"))

from closure.contract import VERSION
from closure.db import connect, migrate
from closure.kernel import Kernel, Settings
from tests.test_m4_apply import approve, build
from tests.test_m4_intakes import create, draft, submit
from tests.test_api import pair


def main(root, schema):
    assert VERSION == "1.3.0" and schema.startswith("t24_")
    old = connect(os.environ["CLOSURE_TEST_URL"], schema)
    try:
        migrate(old)
        k = Kernel(old, Settings(root / "files", root / "receiver", m4=True))
        owner, proposal = build(k, draft(limit=8))
        approve(k, owner, proposal)
        pending = create(k, owner, draft(limit=2, project_name="单列统计 2"))
        submit(k, owner, pending)
        assert len(k.rows("applications")) == 1 and len(k.rows("proposals")) == 2
        with pair(k) as client:
            assert client.get("snapshot").status_code == 200
    finally:
        old.dispose()


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2])
