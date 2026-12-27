"""T27. Deterministic failure injection. A separate opt-in run proves model behaviour."""

import asyncio
import json
import time
import httpx
import pytest

from closure import dialogue
from closure.core import DomainError, uid, fingerprint
from tests.support import world
from tests.test_api import pair, write
from tests.test_m4_identity import identity
from tests.test_m4_connections import setup_gateway, register, probe, perform, frames, data, KEY


def file(text="CHECKPOINT=MAPLE", name="marker.txt"):
    return {"name": name, "text": text, "sha256": fingerprint(text)}


def prepare(k, directory, callback=None, scope="owner-chat", backup=False):
    actor, seen = setup_gateway(k, directory, callback=callback, scope=scope)
    principal = identity(k, "Personal", True)
    route = register(k, actor)
    assert perform(k, probe(k, actor, route))["state"] == "completed"
    second = None
    if backup:
        second = register(k, actor, "spare", 4, 20000)
        assert perform(k, probe(k, actor, second))["state"] == "completed"
    k.command("identity.route", dict(identity_id=principal, primary_id=route, backup_id=second), 1, actor)
    return actor, seen, principal, route, second


def start(k, actor, person, space=None, calls=6):
    c = k.command(
        "conversation.open",
        dict(identity_id=person, space_id=space, max_calls=calls, max_micro_usd=calls * 5000),
        actor=actor,
    )
    return dict(identity_id=person, conversation_id=c["resource"]["id"])


def payload(k, thread, connection, text, attachment=None):
    return dict(
        **thread,
        connection_id=connection,
        connection_version=k.row("connections", connection)["version"],
        identity_version=k.row("identities", thread["identity_id"])["version"],
        ceiling_micro_usd=5000,
        text=text,
        attachment=attachment,
    )


def version(k, thread):
    return k.row("conversations", thread["conversation_id"])["version"]


def send(k, actor, thread, connection, text, attachment=None):
    cmd = payload(k, thread, connection, text, attachment)
    return k.command("turn.request", cmd, version(k, thread), actor)["resource"]["id"]


def read(client, thread):
    return client.get("identities/{identity_id}/conversations/{conversation_id}".format(**thread))


def test_t27_history_corrected_only_same_thread_server_owned_roles_and_private_attachment(
    kernel, tmp_path
):
    k = kernel
    actor, seen, alice, primary, backup = prepare(k, tmp_path, backup=True)
    thread = start(k, actor, alice)
    other = identity(k, "Second")
    # A different person's thread on the very same account must start with empty history.
    k.command("identity.route", dict(identity_id=other, primary_id=primary, backup_id=None), 1, actor)
    sibling = start(k, actor, other)
    one = send(k, actor, thread, primary, "A=54321 B=12345", file())
    assert perform(k, one)["state"] == "completed"
    two = send(k, actor, thread, backup, "Replace A with 44444")
    assert perform(k, two)["state"] == "completed"
    assert k.row("turns", two)["data"]["connection_id"] == backup
    with pair(k) as owner:
        response = read(owner, thread)
        assert response.status_code == 200
        assert response.json()["items"][0]["attachment"] == file()
        assert response.json()["items"][1]["answer"] == "OK"
        assert read(owner, thread | {"identity_id": other}).status_code == 404
        assert not read(owner, sibling).json()["items"]
        for path in (
            "snapshot?limit=200",
            "resources/turns",
            "resources/conversations",
            "resources/turns/" + one,
        ):
            public = owner.get(path)
            assert public.status_code == 200
            for value in ("Replace A with 44444", "MAPLE", "marker.txt", "A=54321", KEY):
                assert value not in public.text and value not in str(k.events())
    three = send(k, actor, thread, primary, "Repeat both; cite the correction.")
    assert perform(k, three)["state"] == "completed"
    history = seen[-1]["messages"]
    assert [m["role"] for m in history] == ["system", "user", "assistant", "user", "assistant", "user"]
    assert "A=54321" in history[1]["content"] and "MAPLE" in history[1]["content"]
    assert history[3]["content"] == "Replace A with 44444"
    assert "44444" not in history[5]["content"]
    fourth = send(k, actor, sibling, primary, "Who are you?")
    assert perform(k, fourth)["state"] == "completed"
    assert "MAPLE" not in str(seen[-1]) and "44444" not in str(seen[-1])
    assert not k.rows("projects") and not k.rows("runs") and not k.rows("tasks")
    assert len(seen) == len(k.rows("_m2_calls")) == 6


def test_t27_local_draft_with_no_policy_and_handoff_without_execution(kernel, tmp_path):
    k = kernel
    actor, seen, person, route, _ = prepare(k, tmp_path)
    gate = k.settings.chat
    k.settings.chat = None
    thread = start(k, actor, person)
    draft = dict(text="Local only", attachment=file())
    k.command("conversation.draft", thread | draft, 1, actor)
    with pytest.raises(DomainError):
        send(k, actor, thread, route, draft["text"])
    with pair(k) as owner:
        assert read(owner, thread).json()["draft"] == draft
    assert len(seen) == 1
    k.settings.chat = gate
    work = send(k, actor, thread, route, "Prepare a table.")
    handoff = dict(**thread, source_turn_id=work, intent="Compare the two groups.")
    with pytest.raises(DomainError):
        k.command("conversation.handoff", handoff, version(k, thread), actor)
    assert perform(k, work)["state"] == "completed"
    other = start(k, actor, person)
    with pytest.raises(DomainError):
        k.command("conversation.handoff", handoff | other, version(k, other), actor)
    k.command("conversation.handoff", handoff, version(k, thread), actor)
    with pair(k) as owner:
        record = read(owner, thread).json()
        assert record["handoff"]["source_turn_id"] == work
        assert record["handoff"]["intent"] == handoff["intent"]
        assert record["draft"] is None
        assert "Compare the two groups." not in owner.get("snapshot").text
    assert "Local only" not in str(seen)
    assert len(seen) == 2
    assert all(not k.rows(kind) for kind in ("missions", "projects", "runs", "tasks", "delegations"))


def test_t27_preview_duplicate_http_retry_refresh_and_message_do_not_send(kernel, tmp_path):
    k = kernel
    actor, seen, person, route, _ = prepare(k, tmp_path)
    thread = start(k, actor, person, calls=1)
    cmd = payload(k, thread, route, "Only one request")
    assert k.command("turn.request", cmd, 1, actor, preview=True)["valid"]
    assert len(seen) == 1
    with pair(k) as owner:
        owner.headers["X-CSRF-Token"] = owner.get("session/csrf").json()["csrf_token"]
        key = uid()
        res = write(owner, "turn.request", cmd, 1, key)
        assert res.status_code == 200
        work = res.json()["resource"]["id"]
        for _ in range(4):
            assert write(owner, "turn.request", cmd, 1, key).json() == res.json()
            assert read(owner, thread).status_code == 200
            assert owner.get("snapshot").status_code == 200
        assert write(owner, "turn.request", cmd | {"text": "new"}, 1, key).status_code == 409
        for _ in range(100):
            if k.row("turns", work)["data"]["state"] == "completed":
                break
            time.sleep(0.02)
        assert read(owner, thread).json()["items"][0]["answer"] == "OK"
        assert write(owner, "turn.request", cmd, 1, uid()).status_code == 409
        for extra in (
            {"role": "assistant"},
            {"history": []},
            {"messages": []},
            {"tool_calls": []},
            {"project_id": uid()},
        ):
            assert write(owner, "turn.request", cmd | extra, version(k, thread)).status_code == 422
        with pytest.raises(DomainError) as exc:
            send(k, actor, thread, route, "Over budget")
        assert exc.value.code == "BUDGET_EXCEEDED"
        w = world(k)
        message = dict(
            project_id=w.project,
            recipient_id=w.agent,
            channel=None,
            body="Ordinary inbox",
            refs=[],
            reply_to=None,
        )
        assert write(owner, "message.send", message).status_code == 200
        assert len(k.rows("messages")) == 1
        assert len(seen) == len(k.rows("_m2_calls")) == 2


@pytest.mark.parametrize(
    "fault",
    [
        "file-type",
        "path",
        "digest",
        "bytes",
        "secret",
        "changed-route",
        "missing-connection",
        "stale-conn",
        "wrong-identity",
        "contact",
        "oversize",
        "wrong-person-version",
        "unassigned",
        "busy",
    ],
)
def test_t27_invalid_inputs_permissions_and_stale_context_are_blocked(kernel, tmp_path, fault):
    k = kernel
    actor, seen, person, route, _ = prepare(k, tmp_path)
    space = k.command("space.create", dict(name="Lab"))["resource"]["id"]
    with pytest.raises(DomainError):
        start(k, actor, person, space)
    k.command("space.contact", dict(space_id=space, identity_id=person), 1)
    thread = start(k, actor, person, space)
    p = payload(k, thread, route, "discuss")
    if fault == "file-type":
        p["attachment"] = file(name="executable.py")
    if fault == "path":
        p["attachment"] = file(name="../marker.txt")
    if fault == "digest":
        p["attachment"] = file() | {"sha256": "0" * 64}
    if fault == "bytes":
        p["attachment"] = file("字" * 800)
    if fault == "secret":
        p["text"] = "Do not pass on " + KEY
    if fault == "changed-route":
        k.command("identity.route", dict(identity_id=person, primary_id=None, backup_id=None), 2, actor)
    if fault == "wrong-person-version":
        p["identity_version"] = 1
    if fault == "missing-connection":
        p["connection_id"] = uid()
    if fault == "stale-conn":
        p["connection_version"] = 1
    if fault == "wrong-identity":
        p["identity_id"] = identity(k)
    if fault == "contact":
        k.command("space.contact", dict(space_id=space, identity_id=None), 2)
    if fault == "oversize":
        p.update(text="字" * 2048, attachment=file("a" * 2048))
    if fault == "unassigned":
        new = register(k, actor, "another")
        assert perform(k, probe(k, actor, new))["state"] == "completed"
        p["connection_id"] = new
    if fault == "busy":
        send(k, actor, thread, route, "already queued")
    with pytest.raises(DomainError):
        k.command("turn.request", p, version(k, thread), actor)
    assert len(seen) == (2 if fault == "unassigned" else 1)


@pytest.mark.parametrize(
    "fault", ["cancel", "revoke", "expire", "pause", "change-identity", "disconnect"]
)
def test_t27_streaming_stop_revocation_abrupt_disconnect_and_no_replay(kernel, tmp_path, fault):
    k = kernel
    started = asyncio.Event()
    blocked = asyncio.Event()

    class Slow(httpx.AsyncByteStream):
        async def __aiter__(self):
            first = next(frames("Partial answer"))
            yield b"data: " + json.dumps(first).encode() + b"\n\n"
            started.set()
            if fault == "disconnect":
                raise httpx.ReadError("stream lost")
            await blocked.wait()

    async def handler(request):
        if json.loads(request.content)["messages"] == dialogue.chat_gateway.PROBE:
            return httpx.Response(200, content=data(frames()))
        return httpx.Response(200, stream=Slow())

    actor, seen, person, route, _ = prepare(k, tmp_path, callback=handler)
    thread = start(k, actor, person)
    work = send(k, actor, thread, route, "request")

    async def scenario():
        exec_task = asyncio.create_task(dialogue.execute(k, work))
        await asyncio.wait_for(started.wait(), 3)
        if fault != "disconnect":
            with pair(k) as owner:
                assert read(owner, thread).json()["items"][-1]["partial"] == "P"
        if fault == "cancel":
            k.command("turn.cancel", dict(**thread, turn_id=work), k.row("turns", work)["version"], actor)
        if fault == "revoke":
            k.command("connection.revoke", dict(connection_id=route), 2, actor)
        if fault == "expire":
            k.revoke_session(actor["session_id"])
        if fault == "pause":
            k.command("system.pause", dict(paused=True, reason="stop"))
        if fault == "change-identity":
            k.command(
                "identity.revise",
                dict(identity_id=person, name="Another", role="Changed", coordinator=True),
                2,
                actor,
            )
        await asyncio.wait_for(exec_task, 3)

    asyncio.run(scenario())
    status = perform(k, work)
    assert status["state"] == ("unknown" if fault == "disconnect" else "cancelled")
    assert "partial" not in k.row("turns", work)["meta"]
    assert status["actual_micro_usd"] is None and status["dispatched"]
    assert len(seen) == 2
    assert k.rows("_m2_calls")[-1]["data"]["state"] == "unknown"
    k.atomic(dialogue.recover)
    assert perform(k, work) == status and len(seen) == 2


def test_t27_recover_orphans_without_network_or_automatic_replay(kernel, tmp_path):
    k = kernel
    actor, seen, person, route, _ = prepare(k, tmp_path)
    first = send(k, actor, start(k, actor, person), route, "not started")
    second = send(k, actor, start(k, actor, person), route, "orphaned")
    k.atomic(lambda tx: dialogue._begin(tx, second))
    k.atomic(dialogue.recover)
    assert perform(k, first)["state"] == "failed"
    assert perform(k, second)["state"] == "unknown"
    assert len(seen) == 1
    assert len(k.rows("_m2_calls")) == 2


def test_t27_public_test_whitelist_blocks_owner_files_names_and_free_text(kernel, tmp_path):
    k = kernel
    actor, seen, person, route, _ = prepare(k, tmp_path, scope="public-test")
    thread = start(k, actor, person)
    prompt = "Turn 1. Remember A=54321 and B=67890 and the marker in the file. Reply with exactly OK."
    for message, attachment in [
        ("My private message", None),
        (prompt, file(text="my own data")),
        (prompt, file(name="private.txt")),
    ]:
        with pytest.raises(DomainError):
            send(k, actor, thread, route, message, attachment)
    work = send(k, actor, thread, route, prompt, file())
    assert perform(k, work)["state"] == "completed"
    assert len(seen) == 2 and "Personal" not in str(seen) and "Research" not in str(seen)
