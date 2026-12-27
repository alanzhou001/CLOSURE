"""T24, T25 and T27. Durable owner contacts are distinct from local execution principals."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path

import pytest

from closure import execution
from closure.core import DomainError, uid
from tests.support import task, world
from tests.test_api import pair, write
from tests.test_domain_transactions import accepted, other_world


def identity(k, name="Lin", coordinator=False):
    result = k.command("identity.create", dict(name=name, role="Research", coordinator=coordinator))
    return result["resource"]["id"]


def bind(k, person, w):
    agent = k.row("agents", w.agent)
    return k.command(
        "participation.bind",
        dict(identity_id=person, project_id=w.project, agent_id=w.agent),
        agent["version"],
    )["resource"]["id"]


@pytest.mark.parametrize("m4_first", [False, True])
def test_t24_t25_t27_owner_pairing_survives_a_second_workbench(kernel, tmp_path, m4_first):
    """Simulate a shared browser cookie jar on two loopback ports, in both pairing orders."""
    from closure.db import migrate
    from closure.kernel import Kernel, Settings
    from tests.test_m4_upgrade import empty

    with empty() as (engine, _):
        migrate(engine)
        kernel.settings.origin = "http://127.0.0.1:8643"
        separate = Kernel(
            engine,
            Settings(
                files=tmp_path / "m4",
                receiver=tmp_path / "isolated",
                origin="http://127.0.0.1:8644",
                m4=True,
            ),
        )
        first, second = (separate, kernel) if m4_first else (kernel, separate)
        with pair(first) as a, pair(second) as b:
            a.cookies.update(b.cookies)
            b.cookies.update(a.cookies)
            assert [c.get("snapshot").status_code for c in (a, b)] == [200, 200]
            current, legacy = (a, b) if m4_first else (b, a)
            assert set(current.cookies) == {"closure_m4_session", "closure_session"}
            assert current.get("dialogue/gateway").json() == {"enabled": False}
            assert legacy.get("resources/identities").status_code == 501
            for c in (current, legacy):
                c.headers["X-CSRF-Token"] = c.get("session/csrf").json()["csrf_token"]
            assert (
                write(
                    current,
                    "space.create",
                    dict(name="Wrong instance"),
                    headers={"X-CSRF-Token": legacy.headers["X-CSRF-Token"]},
                ).status_code
                == 403
            )
            assert (
                write(
                    current, "identity.create", dict(name="Review", role="Research", coordinator=False)
                ).status_code
                == 200
            )
            assert write(legacy, "space.create", dict(name="Local")).status_code == 200
            assert not kernel.rows("identities") and not separate.rows("spaces")
            # Neither the other cookie nor an untrusted Origin is a fallback.
            assert current.get("snapshot", headers={"Origin": kernel.settings.origin}).status_code == 403
            current.cookies.delete("closure_m4_session")
            assert current.get("snapshot").status_code == 401
            assert legacy.get("snapshot").status_code == 200
            legacy.cookies.delete("closure_session")
            assert legacy.get("snapshot").status_code == 401


def test_t25_empty_owner_directory_one_coordinator_and_space_without_project(kernel):
    k = kernel
    k.settings.m4 = True

    def appoint(name):
        try:
            return identity(k, name, True)
        except DomainError as err:
            assert err.code == "STALE_VERSION"
            return None

    with ThreadPoolExecutor(2) as pool:
        winners = list(pool.map(appoint, ["Lin", "Chen"]))
    assert winners.count(None) == 1
    [chief] = [x for x in winners if x]
    second = identity(k)
    assert chief != second
    space = k.command("space.create", {"name": "Study"})["resource"]["id"]
    assert not k.row("spaces", space)["data"].get("contact_id")
    change = dict(space_id=space, identity_id=second)
    with pair(k) as owner:
        owner.headers["X-CSRF-Token"] = owner.get("session/csrf").json()["csrf_token"]
        assert write(owner, "space.contact", change, 1).status_code == 200
        assert write(owner, "space.contact", change, 1).status_code == 409
        result = owner.get("resources/spaces/" + space).json()["data"]
        assert result["contact_id"] == second and result["steward_id"] is None
        directory = owner.get("resources/identities").json()["items"]
        assert {x["id"] for x in directory} == {chief, second}
        assert write(owner, "space.contact", change | {"identity_id": None}, 2).status_code == 200
        assert owner.get("resources/spaces/" + space).json()["data"]["contact_id"] is None
        assert (
            write(
                owner,
                "identity.revise",
                dict(identity_id=second, name="Li", role="Research", coordinator=True),
                1,
            ).status_code
            == 409
        )
        assert (
            write(
                owner,
                "identity.revise",
                dict(identity_id=second, name="Li", role="Research", coordinator=False),
                1,
            ).status_code
            == 200
        )
        assert k.row("identities", second)["data"]["name"] == "Li"
    assert not any(
        k.rows(kind)
        for kind in ["projects", "missions", "tasks", "agents", "runs", "grants", "_m2_calls"]
    )


def test_t25_shared_identity_explicit_membership_revocation_and_material_scope(kernel):
    k = kernel
    k.settings.m4 = True
    person = identity(k)
    other_person = identity(k, "Wang")
    a = world(k)
    b = other_world(k, a)
    _, alpha = accepted(k, a.project, "v1")
    _, beta = accepted(k, b.project, "v2")
    original_grants = k.rows("grants")
    with pytest.raises(DomainError, match="SCOPE_DENIED"):
        k.command(
            "participation.bind", dict(identity_id=person, project_id=b.project, agent_id=a.agent), 1
        )
    first = bind(k, person, a)
    second = bind(k, person, b)
    with pytest.raises(DomainError, match="STALE_VERSION"):
        bind(k, other_person, b)
    assert k.rows("grants") == original_grants
    a.graph([task("opaque", assigned_agent_id=a.agent)])
    a.schedule()
    lease, actor = a.claim()
    with pair(k) as owner:

        def fetch(project, principal=person):
            return owner.get(f"identities/{principal}/projects/{project}/materials")

        assert fetch(a.project, other_person).status_code == 403
        before = [fetch(p).json() for p in [a.project, b.project]]
        assert before[0]["versions"] == [alpha]
        assert before[1]["versions"] == [beta]
        assert alpha["id"] not in json.dumps(before[1])
        args = dict(participation_id=first)
        k.command("participation.revoke", args, 1)
        with pytest.raises(DomainError, match="STALE_VERSION"):
            k.command("participation.revoke", args, 1)
        with pytest.raises(DomainError):
            k.atomic(lambda tx: execution.lease(tx, tx.get("runs", lease["run_id"])), actor)
        assert fetch(a.project).status_code == 403
        assert fetch(b.project).json() == before[1]
        assert k.row("participations", second)["data"]["state"] == "active"
        assert not k.atomic(lambda tx: tx.allowed(a.agent, a.project, "knowledge.read"))
        assert k.atomic(lambda tx: tx.allowed(b.agent, b.project, "knowledge.read"))
        assert not k.atomic(lambda tx: tx.allowed(a.agent, b.project, "knowledge.read"))
        b.graph([task("ok", assigned_agent_id=b.agent)])
        assert b.schedule()
        assert b.claim()[0]["agent_id"] == b.agent
        if folder := os.getenv("CLOSURE_EVIDENCE"):
            (Path(folder) / "t25.json").write_text(
                json.dumps(
                    dict(
                        identities=len(k.rows("identities")),
                        distinct_roles=a.agent != b.agent,
                        projects=len(before),
                        before=[len(item["versions"]) for item in before],
                        after=[fetch(a.project).status_code, fetch(b.project).status_code],
                        unrelated=fetch(b.project, other_person).status_code,
                        grants_created_by_binding=0,
                        old_lease_rejected=True,
                        second_worker_claimed=True,
                    ),
                    indent=2,
                )
            )


def test_t25_unprivileged_binding_does_not_create_grants(kernel):
    k = kernel
    k.settings.m4 = True
    a = world(k)
    b = other_world(k, a)
    person = identity(k)
    bind(k, person, a)
    for grant in k.rows("grants"):
        if grant["data"]["principal_id"] == b.agent:
            k.command(
                "grant.configure",
                dict(action="revoke", grant_id=grant["id"], reason="no permissions"),
                grant["version"],
            )
    bind(k, person, b)
    with pair(k) as owner:
        assert owner.get(f"identities/{person}/projects/{b.project}/materials").status_code == 403
        assert owner.get(f"identities/{person}/projects/{a.project}/materials").status_code == 200
    with pytest.raises(DomainError):
        k.command("space.contact", dict(space_id=a.space, identity_id=uid()), 1)
