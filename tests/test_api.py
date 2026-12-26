from closure.api import create_app
from closure.core import uid
from fastapi.testclient import TestClient

from tests.support import task, world
from tests.test_kernel import capability


def pair(kernel):
    token = kernel.pairing()
    owner = TestClient(
        create_app(kernel),
        base_url=kernel.settings.origin + "/api/v1/",
        headers={"Origin": kernel.settings.origin, "X-Closure-Contract": "1.1.1"},
    )
    assert owner.post("session/pair", json={"pairing_token": token}).status_code == 204
    assert owner.post("session/pair", json={"pairing_token": token}).status_code == 401
    return owner


def write(client, name, p, v=None, key=None, headers=None):
    return client.post(
        "commands",
        json=dict(type=name, expected_version=v, payload=p),
        headers={"Idempotency-Key": key or uid(), **(headers or {})},
    )


def test_t02_t03_real_routes_enforce_identity_origin_csrf_replay(kernel):
    owner = pair(kernel)
    p = capability("local")
    assert write(owner, "capability.configure", p).status_code == 403
    owner.headers["X-CSRF-Token"] = owner.get("session/csrf").json()["csrf_token"]
    for header, status in [
        ({"Origin": "http://localhost.invalid"}, 403),
        ({"X-Closure-Contract": "1.1"}, 400),
    ]:
        assert write(owner, "capability.configure", p, headers=header).status_code == status
    assert write(owner, "capability.configure", p | {"mode": "live"}).status_code == 501
    assert write(owner, "capability.configure", p | {"actor": "O"}).status_code == 422
    key = uid()
    created = write(owner, "capability.configure", p, key=key)
    assert created.status_code == 200, created.text
    assert write(owner, "capability.configure", p, key=key).json() == created.json()
    assert write(owner, "capability.configure", p | {"alias": "collision"}, key=key).status_code == 409
    assert len(kernel.rows("capabilities")) == 1
    assert owner.get("resources/schedules").status_code == 501
    assert owner.get("worker/lease").status_code == 403
    assert (
        owner.get("resources/capabilities").json()["items"][0]["id"] == created.json()["resource"]["id"]
    )
    assert "closure_session" not in str(kernel.events())
    owner.cookies.clear()
    assert owner.get("snapshot").status_code == 401


def test_t14_frozen_view_and_revoke(kernel):
    world(kernel)
    owner = pair(kernel)
    head = owner.get("snapshot?limit=2").json()
    assert head["coverage"] == "partial"
    new = kernel.command("space.create", {"name": "late"})["resource"]["id"]
    second = owner.get(
        "snapshot", params=dict(limit=2, view_id=head["view_id"], cursor=head["next_cursor"])
    ).json()
    assert second["as_of_cursor"] == head["as_of_cursor"]
    assert not any(r["id"] == new for r in second["resources"])
    g = kernel.rows("grants")[0]
    kernel.command(
        "grant.configure", dict(action="revoke", grant_id=g["id"], reason="changed"), g["version"]
    )
    assert (
        owner.get(
            "snapshot", params=dict(limit=2, view_id=head["view_id"], cursor=head["next_cursor"])
        ).status_code
        == 410
    )
    assert owner.get("snapshot").json()["as_of_cursor"] > head["as_of_cursor"]


def test_t09_worker_routes(kernel):
    w = world(kernel)
    w.graph([task()])
    w.schedule()
    client = TestClient(
        create_app(kernel),
        base_url=kernel.settings.origin + "/api/v1/",
        headers={"X-Closure-Contract": "1.1.1", "Authorization": "Bearer " + w.worker_token},
    )
    key = uid()

    def claim():
        return client.post(
            "worker/claim", json=dict(runtime_ids=[w.runtime]), headers={"Idempotency-Key": key}
        )

    lease = claim().json()["lease"]
    assert claim().json()["lease"] == lease
    assert client.get("worker/receipts/" + key).json()["status"] == "committed"
    assert client.get("snapshot").status_code == 403
    exchange = client.post("worker/exchange", json={"claim_id": lease["claim_id"]}).json()
    client.headers["Authorization"] = "Bearer " + exchange["run_token"]
    full = client.get("worker/lease").json()
    assert full["run_id"] == lease["run_id"]
    assert client.get("worker/context/" + full["snapshot_id"]).status_code == 200
    assert client.get("worker/context/" + uid()).status_code in (403, 404)
    body = dict(run_id=full["run_id"], fence=full["fence"])
    assert (
        client.post("worker/heartbeat", json=body, headers={"Idempotency-Key": uid()}).status_code == 200
    )
    kernel.command(
        "worker.revoke",
        dict(worker_id=w.worker, reason="stop"),
        kernel.row("workers", w.worker)["version"],
    )
    assert client.get("worker/lease").status_code in (401, 409)


def test_t03_reject_ambiguous_json_and_invalid_payload_types(kernel):
    owner = pair(kernel)
    owner.headers.update(
        {
            "X-CSRF-Token": owner.get("session/csrf").json()["csrf_token"],
            "Content-Type": "application/json",
            "Idempotency-Key": uid(),
        }
    )
    for raw in [
        b'{"type":1,"type":2}',
        b'{"bad":NaN}',
        b'{"bad":1e999}',
        rb'{"bad":"\ud800"}',
        rb'{"bad":"\u0000"}',
    ]:
        assert owner.post("commands", content=raw).status_code == 400
    assert (
        owner.post("commands", json={"type": [], "expected_version": None, "payload": {}}).status_code
        == 422
    )
    assert (
        owner.post(
            "commands",
            json={"type": "space.create", "expected_version": None, "payload": {"name": "a"}},
            headers=[("origin", kernel.settings.origin), ("origin", "https://example.invalid")],
        ).status_code
        == 400
    )
    assert not kernel.events()
