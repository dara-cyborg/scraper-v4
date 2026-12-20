import asyncio
import json
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest

from app.api.v1.jobs import fake_enabled
from app.core.clock import FakeClock
from app.core.event_bus import EventBus
from app.core.scheduler import Scheduler
from app.main import app
from app.security import COOKIE

V = {"schema_version": 1}
LOGIN = "/api/v1/auth/login"
PAUSE = "/api/v1/pause"
HOST = "127.0.0.1:8000"
ORIGIN = f"http://{HOST}"


async def login(client):
    del client.headers["x-hub-token"]
    response = await client.post(LOGIN, json=V | {"token": "synthetic"})
    assert response.status_code == 200
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "synthetic" not in cookie
    return client.cookies[COOKIE]


async def test_dashboard(client):
    assert (await client.post(LOGIN, json=V | {"token": "bad"})).status_code == 401
    assert (
        await client.post(
            LOGIN, json=V | {"token": "synthetic"}, headers={"host": "localhost:8000"}
        )
    ).status_code == 403
    await login(client)
    assert (await client.post(PAUSE, json=V)).status_code == 403
    client.headers["X-Hub-Client"] = "dashboard"
    assert (await client.post(PAUSE, json=V)).status_code == 200
    for key, value in [
        ("host", "example.invalid:8000"),
        ("origin", "null"),
        ("origin", "http://localhost"),
    ]:
        assert (await client.post(PAUSE, json=V, headers={key: value})).status_code == 403
    assert (await client.post(PAUSE, json=V, headers={"X-Hub-Token": "wrong"})).status_code == 401
    del client.headers["origin"]
    assert (await client.post(PAUSE, json=V)).status_code == 403


@asynccontextmanager
async def socket(host=HOST, origin=ORIGIN, cookie=None):
    incoming, outgoing = asyncio.Queue(), asyncio.Queue()
    headers = [(b"host", host.encode()), (b"origin", origin.encode())]
    if cookie:
        headers.append((b"cookie", f"{COOKIE}={cookie}".encode()))
    scope = {
        "type": "websocket",
        "path": "/api/v1/ws",
        "headers": headers,
        "scheme": "ws",
        "query_string": b"",
        "root_path": "",
        "subprotocols": [],
    }
    task = asyncio.create_task(app(scope, incoming.get, outgoing.put))
    incoming.put_nowait({"type": "websocket.connect"})

    async def receive():
        return await asyncio.wait_for(outgoing.get(), 7)

    try:
        yield incoming, receive
    finally:
        incoming.put_nowait({"type": "websocket.disconnect", "code": 1000})
        await asyncio.wait_for(task, 2)


async def test_ws_timeout(client):
    async with socket() as (_, receive):
        assert (await receive())["type"] == "websocket.accept"
        start = asyncio.get_running_loop().time()
        assert (await receive())["code"] == 1008
        assert 4.8 <= asyncio.get_running_loop().time() - start < 7
    assert not app.state.bus.listeners


async def test_ws_rejections(client):
    for args in ({"host": "example.invalid:8000"}, {"origin": "null"}):
        async with socket(**args) as (_, receive):
            assert (await receive())["type"] == "websocket.close"
    for raw in (
        "invalid",
        '{"type":"auth","token":"wrong"}',
        '{"type":"pause"}',
        '{"type":"auth","client":"dashboard"}',
    ):
        async with socket() as (incoming, receive):
            assert (await receive())["type"] == "websocket.accept"
            incoming.put_nowait({"type": "websocket.receive", "text": raw})
            assert (await receive())["code"] == 1008
    assert not app.state.bus.listeners


@pytest.mark.parametrize("dashboard", [True, False])
async def test_ws_delivery(client, dashboard):
    cookie = None
    auth = {"type": "auth", "token": "synthetic"}
    if dashboard:
        cookie = await login(client)
        client.headers["X-Hub-Client"] = "dashboard"
        auth = {"type": "auth", "client": "dashboard"}
    async with socket(cookie=cookie) as (incoming, receive):
        assert (await receive())["type"] == "websocket.accept"
        incoming.put_nowait({"type": "websocket.receive", "text": json.dumps(auth)})
        await asyncio.sleep(0)
        assert app.state.bus.listeners
        assert (await client.post(PAUSE, json=V)).status_code == 200
        frame = await receive()
        assert json.loads(frame["text"]) == {
            "type": "pause.changed",
            "v": 1,
            "ts": "1970-01-01T00:00:50Z",
            "server_time": 50,
            "data": {"global_pause": True},
        }
    assert not app.state.bus.listeners


async def test_committed_events(client, monkeypatch):
    monkeypatch.setitem(app.dependency_overrides, fake_enabled, lambda: True)
    db = app.state.db

    async def post(path, data):
        response = await client.post("/api/v1/" + path, json=V | data)
        response.raise_for_status()
        return response.json()

    with app.state.bus.subscribe() as queue:
        session = await post(
            "streams:attach",
            dict(
                post_url="https://www.facebook.com/synthetic/videos/42/",
                tab_id=1,
                extension_version="test",
                selector_profile="fake",
            ),
        )
        await post(
            "streams/" + session["stream_id"] + "/heartbeat", {"session_id": session["session_id"]}
        )
        comment = await post(
            "events/comments",
            session
            | dict(
                client_event_id=str(uuid4()),
                capture_mode="live",
                post_id="42",
                external_comment_id="900",
                author_key="buyer",
                author_name="Test",
                text="private",
                has_attachment=False,
                dm_state="available",
                selector_profile="fake",
            ),
        )
        cid = comment["id"]
        await post(f"comments/{cid}/preflight", {})
        await post(
            f"comments/{cid}/trigger", dict(do_dm=True, do_print=False, idempotency_key="intent")
        )
        await db.write(lambda c: Scheduler(c, app.state.clock).state._put("dm_daily_cap", 0))
        app.state.clock.advance(5)
        await db.write(lambda c: Scheduler(c, app.state.clock).tick())
        early = [queue.get_nowait() for _ in range(queue.qsize())]
        assert not any(e["type"] == "dm.ready" for e in early)
        await db.write(lambda c: Scheduler(c, app.state.clock).state._put("dm_daily_cap", 200))
        await db.write(lambda c: Scheduler(c, app.state.clock).tick())
        claim = await post("dm/claim", session | {"worker_id": "fake"})
        path = f"actions/{claim['action_id']}/"
        lease = {"lease_token": claim["lease_token"]}
        await post(path + "checkpoint", session | lease | {"stage": "about_to_send"})
        await post(path + "ack", lease | {"outcome": "sent_unconfirmed"})
        await post(
            "events/comments:update",
            session | dict(comment_id=cid, post_id="42", dm_state="replied"),
        )
        await post("pause", {})
        await db.write(
            lambda c: c.exec_driver_sql(
                "INSERT INTO settings VALUES ('dm_template','\"private\"','1970-01-01T00:00:55Z')"
            )
        )
        events = early + [queue.get_nowait() for _ in range(queue.qsize())]
        kinds = [e["type"] for e in events]
        assert set(kinds) == {
            "comment.created",
            "comment.updated",
            "job.queued",
            "job.updated",
            "action.updated",
            "dm.ready",
            "preflight.request",
            "alert.raised",
            "alert.acked",
            "pause.changed",
            "stream.health",
            "settings.changed",
        }
        assert kinds.count("dm.ready") == 1
        assert kinds.index("job.queued") < kinds.index("dm.ready") < kinds.index("alert.raised")
        assert kinds.index("alert.raised") < kinds.index("alert.acked")
        assert "private" not in json.dumps(events) and lease["lease_token"] not in json.dumps(
            events
        )

        def abort(c):
            c.exec_driver_sql("UPDATE comments SET text='rollback'")
            raise ValueError

        with pytest.raises(ValueError):
            await db.write(abort)
        assert queue.empty()


def test_slow_subscriber():
    bus = EventBus(FakeClock(), capacity=1)
    with bus.subscribe() as slow, bus.subscribe() as fast:
        bus.publish([("comment.created", {})])
        fast.get_nowait()
        bus.publish([("comment.updated", {})])
        assert slow.get_nowait() is None
        assert fast.get_nowait()["type"] == "comment.updated"
