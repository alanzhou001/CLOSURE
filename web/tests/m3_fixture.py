"""Create two real eligible projects in the isolated browser database."""

import os, re
from closure.service import open_kernel
from tests.support import world
from tests.test_m3_schedule import accepted
from closure import operations

assert os.getenv("CLOSURE_E2E") == "1" and re.fullmatch("e2e_[a-f0-9]{32}", os.environ["CLOSURE_SCHEMA"])
k = open_kernel()
assert not k.rows("projects")
from tests.test_domain_transactions import other_world, accepted as knowledge

first = world(k)
for name, w in [("复现实验", first), ("周报核验", other_world(k, first, "统计复核"))]:
    k.command(
        "project.revise",
        dict(project_id=w.project, name=name, reason="fixture"),
        k.row("projects", w.project)["version"],
    )
    knowledge(k, w.project)
    accepted(k, w, "daily")
k.atomic(operations.daily)
k.engine.dispose()
