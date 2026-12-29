"""Two independent intakes sharing one specialist. Only public or generated inputs."""

from pathlib import Path
import os
import subprocess
import sys

from closure import code_case
from closure.client import Client
from scripts.m4_live import check, read
from scripts.m5_cases import draft, setup

TITLES = ("科研复现", "工程修复")


def synthetic():
    from tests.test_engineering import case
    from tests.test_reproduction import DATA, study

    fixture = case()
    fixture["id"] = "f35ceecd-d5b8-4d09-b173-803a119867a9"
    from closure.core import digest

    fixture["repository"] = digest("synthetic-project")
    return dict(
        research=dict(
            route="research",
            study=study(),
            data=DATA,
            objectives=["按固定分组复算每组均值。", "说明各组与原表的差异和限制。"],
        ),
        engineering=dict(
            route="engineering",
            engineering=code_case.check(fixture),
            case=fixture,
            objectives=["修复比例函数，返回输入整数的两倍。", "独立复核补丁与边界条件。"],
        ),
    )


def document(trial, people, until, space, index, *, spawn=True):
    """Assignments, egress and spending are signed before either release."""
    expert, lead, _ = people
    data = trial["engineering" if index else "research"]
    participants = [expert, lead] if index or not spawn else [expert, expert]
    doc = draft(data, participants, until)
    doc.update(
        receiver="agent" if index else "space",
        identity_id=expert if index else lead,
        project_name=TITLES[index],
        space_id=space,
        space_name="",
    )
    o = doc["orchestration"]
    o.update(pool=list(dict.fromkeys(participants)), summary=True, hold=True, weight=6 if index else 2)
    if not index and spawn:
        o.update(spawn=True)
    return doc


def bootstrap(user):
    # Separate the receiving expert, space lead and summary-only coordinator.
    profile = {}
    (ceo, expert), until = setup(
        user, dict(route="research"), profile, roles={"青桐": "跨项目协调", "观澜": "科研复现与工具开发"}
    )
    lead = user.command(
        "identity.create", dict(name="南星", role="空间负责人、独立代码复核", coordinator=False)
    )["resource"]["id"]
    user.command(
        "identity.route", dict(identity_id=lead, primary_id=profile["links"][0], backup_id=None), 1
    )
    space = user.command("space.create", dict(name="复现与工具"))["resource"]["id"]
    user.command("space.contact", dict(space_id=space, identity_id=lead), 1)
    return [expert, lead, ceo], space, until


def stage(user, trial, index):
    if not index:
        people, space, until = bootstrap(user)
    else:
        [s] = user.resources("spaces")
        space = s["id"]
        who = {r["data"]["name"]: r["id"] for r in user.resources("identities")}
        people = [who["观澜"], who["南星"], who["青桐"]]
        [first] = user.resources("applications")
        until = user.get("intakes/" + first["data"]["intake_id"])["review"]["draft"]["orchestration"][
            "until"
        ]
    body = document(trial, people, until, space, index)
    intake = user.command("intake.open", dict(draft=body, source=None))["resource"]["id"]
    state = user.get("intakes/" + intake)
    user.command(
        "proposal.submit",
        dict(intake_id=intake, draft=body, prior_id=None, prior_digest=None),
        state["version"],
    )
    proof = user.get("intakes/" + intake)["review"]
    check(body == proof["draft"] and proof["execution_digest"], "Review changed")
    return intake


def main():
    import re

    if os.environ.get("CLOSURE_E2E") == "1" and re.fullmatch(
        r"e2e_[a-f0-9]{32}", os.environ.get("CLOSURE_SCHEMA", "")
    ):
        trial = synthetic()
    else:
        check(os.environ["CLOSURE_PUBLIC_RUN"] in ("m6-offline", "m6-guarded"), "test workbench only")
        trial = read(Path(os.environ["CLOSURE_EVIDENCE"]) / "trial.json")
    check(sys.argv[1:] in (["0"], ["1"]), "choose a project")
    user = Client(os.environ["CLOSURE_ORIGIN"])
    try:
        user.pair(subprocess.check_output([sys.executable, "-m", "closure", "issue"], text=True).strip())
        print(stage(user, trial, int(sys.argv[1])))
    finally:
        user.close()


if __name__ == "__main__":
    main()
