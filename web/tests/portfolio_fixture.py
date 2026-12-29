"""Local browser case. The synthetic model handles never refer to workstation credentials."""

from pathlib import Path
import os
import re
import sys

import httpx

from closure import model_access as access
from closure.core import uid
from closure.service import open_kernel
from m4_fixture import respond
from tests.test_m4_model_access import allowance, check_link, link, perform
from tests.test_teamwork import approve, propose, work


def accounts(k):
    v = access.Vault(
        Path(os.environ["CLOSURE_HOME"]).resolve() / "model-keys",
        transport=httpx.MockTransport(respond),
        prompt=lambda p: "private-fixture-credential-" + p,
    )
    k.settings.models = v
    a = k.authenticate(k.pair(k.pairing()))
    h = {p: v.add(p, uid(), lambda: None)["credential_ref"] for p in access.PROVIDERS}
    k.command("account.configure", allowance(k, max_calls=40, max_micro_usd=300000), actor=a)
    people = []
    routes = []
    for role, model in zip(["方舟", "南星"], ["deepseek-flash", access.NANO], strict=True):
        c = link(k, a, h, model, alias=role + " · 验收", max_calls=20, max_micro_usd=125000)
        probe = check_link(k, a, c)
        assert perform(k, probe)["state"] == "completed"
        routes.append(c)
        i = k.command(
            "identity.create",
            dict(name=role, role="数据核查" if not people else "空间负责人", coordinator=False),
            actor=a,
        )["resource"]["id"]
        k.command("identity.route", dict(identity_id=i, primary_id=c, backup_id=None), 1, a)
        people.append(i)
    chief = k.command("identity.create", dict(name="CEO", role="调度协调", coordinator=True), actor=a)[
        "resource"
    ]["id"]
    k.command("identity.route", dict(identity_id=chief, primary_id=routes[0], backup_id=None), 1, a)
    return a, people, chief


def seed(k):
    a, people, _ = accounts(k)
    space = k.command("space.create", dict(name="观测数据"), actor=a)["resource"]["id"]
    k.command("space.contact", dict(space_id=space, identity_id=people[1]), 1, a)
    for i, region in enumerate(("北区", "南区")):
        doc = work(k, pool=[people[0]], weight=1 + 5 * i, summary=True, retries=0, hold=True)
        doc.update(
            receiver="agent" if i else "space",
            identity_id=people[0] if i else people[1],
            space_id=space,
            space_name="",
            project_name=region + "差异复算",
            goal=region + "抽样核对",
        )
        doc["tasks"] = doc["tasks"][:1]
        doc["criteria"] = doc["criteria"][:1]
        doc["tasks"][0]["objective"] = region + "分组变化核对"
        approve(k, a, propose(k, a, doc))


def reuse(k):
    import json
    from closure import runner
    from tests.support import world
    from tests.test_teamwork import loopback, read, decide
    from tests.test_domain_transactions import other_world, accepted
    from tests.test_m4_conversation_projects import review, target
    from tests.test_m4_dialogue import start
    from tests.test_m4_identity import bind

    actor, people, chief = accounts(k)
    a = world(k)
    b = other_world(k, a, name="南区校验")
    bind(k, people[0], a)
    thread = start(k, actor, chief)
    doc = work(k, pool=[people[0]], retries=0)
    doc.update(
        space_id=k.row("missions", a.mission)["data"]["space_id"],
        space_name="",
        project_name=k.row("projects", a.project)["data"]["name"],
        target=target(k, a.project),
    )
    q = review(k, actor, thread, doc)
    app = approve(k, actor, q)["resource"]["id"]
    with loopback(k):
        runner.tick(k, True)
    record = read(k, actor, q["intake_id"])["delivery"]
    assert record["state"] == "submitted"
    decide(k, actor, record)
    tid = k.row("applications", app)["data"]["task_ids"][0]
    source = k.row("tasks", tid)["data"]["required_inputs"][0]["id"]
    accepted(k, a.project)
    print(
        json.dumps(
            dict(
                a=a.project,
                b=b.project,
                person=people[0],
                source=source,
                cols=doc["orchestration"]["columns"],
            )
        )
    )


def main():
    if os.getenv("CLOSURE_E2E") != "1" or not re.fullmatch(
        r"e2e_[a-f0-9]{32}", os.environ["CLOSURE_SCHEMA"]
    ):
        raise RuntimeError("A temporary browser database is required")
    kernel = open_kernel()
    if sys.argv[1:] == ["seed"]:
        seed(kernel)
    elif sys.argv[1:] == ["reuse"]:
        reuse(kernel)
    else:
        raise ValueError("Unsupported setup")


if __name__ == "__main__":
    main()
