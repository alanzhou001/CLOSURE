"""Create an accepted local commission and a pending 1.4 proposal, without model access."""

import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path.cwd()))
sys.path.insert(0, str(Path.cwd() / "backend"))

from closure.contract import VERSION
from closure.db import connect, migrate
from closure.kernel import Kernel, Settings
from tests.test_m4_conversation_projects import prepare, review, apply
from tests.test_m4_intakes import draft
from tests.test_api import pair


def main(root, schema):
    assert VERSION == "1.4.0" and schema.startswith("t24_")
    engine = connect(os.environ["CLOSURE_TEST_URL"], schema)
    try:
        migrate(engine)
        k = Kernel(engine, Settings(root / "files", root / "receiver", m4=True))
        owner, thread = prepare(k)
        apply(k, owner, review(k, owner, thread, draft(limit=4)))
        review(k, owner, thread, draft(limit=2, project_name="另一个项目"))
        assert len(k.rows("applications")) == 1 and len(k.rows("proposals")) == 2
        assert not k.rows("turns")
        with pair(k) as client:
            assert client.get("snapshot").status_code == 200
    finally:
        engine.dispose()


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2])
