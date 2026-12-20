import asyncio
from uuid import uuid4

import pytest

from app.main import app

BASE = "http://127.0.0.1:8000"
ATTACH = "/api/v1/streams:attach"
COMMENTS = "/api/v1/events/comments"


def attach(tab=1, video="42", takeover=False):
    return dict(
        schema_version=1,
        tab_id=tab,
        extension_version="test",
        selector_profile="fake",
        post_url=f"https://www.facebook.com/synthetic/videos/{video}/?tracking=1#fragment",
        takeover=takeover,
    )


def event(session, external=None):
    return dict(
        **session,
        post_id="42",
        client_event_id=str(uuid4()),
        external_comment_id=external,
        author_key="synthetic",
        author_name="Buyer",
        text="item",
        has_attachment=False,
        dm_state="none",
        capture_mode="live",
        selector_profile="fake",
    )


def scoped(session):
    return {"schema_version": 1, "session_id": session["session_id"]}


@pytest.mark.parametrize(
    ("header", "status"),
    [({"X-Hub-Token": "invalid"}, 401), ({"Host": "invalid"}, 403), ({"Origin": "null"}, 403)],
)
async def test_guard(client, header, status):
    response = await client.post(ATTACH, json=attach(), headers=header)
    assert response.status_code == status
    assert response.json()["schema_version"] == 1


async def test_leader(client):
    results = await asyncio.gather(*(client.post(ATTACH, json=attach(tab)) for tab in (1, 2)))
    assert sorted(r.status_code for r in results) == [200, 409]
    winner = next(i for i, r in enumerate(results) if r.status_code == 200)
    assert results[1 - winner].json()["error"]["code"] == "STREAM_ACTIVE_ELSEWHERE"
    first = results[winner].json()
    url = f"/api/v1/streams/{first['stream_id']}"
    assert (await client.post(url + "/heartbeat", json=scoped(first))).status_code == 200
    stored = await app.state.db.read(
        lambda c: c.exec_driver_sql("SELECT post_url,last_heartbeat_at FROM streams").one()
    )
    assert stored == ("https://www.facebook.com/synthetic/videos/42/", 50)
    assert (await client.post(ATTACH, json=attach(3, "43"))).status_code == 409
    second = (await client.post(ATTACH, json=attach(3, takeover=True))).json()
    assert second["stream_id"] == first["stream_id"]
    assert second["session_id"] != first["session_id"]
    for path in ("/heartbeat", "/end"):
        assert (await client.post(url + path, json=scoped(first))).status_code == 409
    assert (await client.post(COMMENTS, json=event(first))).status_code == 409
    assert (await client.post(ATTACH, json=attach(3))).status_code == 409
    resume = attach(3) | {"previous_session_id": second["session_id"]}
    reload = (await client.post(ATTACH, json=resume)).json()
    assert (await client.post(ATTACH, json=resume)).status_code == 409
    assert reload["session_id"] != second["session_id"]
    assert (await client.post(url + "/end", json=scoped(reload))).status_code == 200
    assert (await client.post(COMMENTS, json=event(reload))).status_code == 409
    assert (await client.post(ATTACH, json=attach(4, "43"))).status_code == 200


async def test_ingest_batch(client):
    session = (await client.post(ATTACH, json=attach())).json()
    body = event(session, "10")
    missing = body.copy()
    del missing["post_id"]
    assert (await client.post(COMMENTS, json=missing)).status_code == 422
    bad = body | {"post_id": "43"}
    mismatch = await client.post(COMMENTS, json=bad)
    assert mismatch.status_code == 409 and mismatch.json()["error"]["code"] == "STREAM_MISMATCH"
    created = await client.post(COMMENTS, json=body)
    assert created.status_code == 201
    for retry in (body, event(session, "10")):
        known = await client.post(COMMENTS, json=retry)
        assert known.status_code == 200 and known.json() == created.json()
    batch = [event(session), bad, body, event(session), body | {"external_comment_id": "15"}]
    results = (
        await client.post(COMMENTS + ":batch", json={"schema_version": 1, "events": batch})
    ).json()
    assert [r["status"] for r in results["results"]] == [201, 409, 200, 201, 409]
    assert [r["comment"]["seq"] for r in results["results"] if "comment" in r] == [2, 1, 3]


async def test_snapshot_updates(client):
    session = (await client.post(ATTACH, json=attach())).json()
    endpoint = f"/api/v1/streams/{session['stream_id']}/snapshot"
    body = scoped(session) | {"post_id": "42", "events": [event(session), event(session, "2")]}
    wrong = body | {"events": [event(session), event(session) | {"post_id": "4"}]}
    assert (await client.post(endpoint, json=wrong)).status_code == 409
    assert (await client.post(endpoint, json=body)).json()["inserted"] == 2
    assert (await client.post(endpoint, json=body)).json()["known"] == 2
    row = (await client.post(COMMENTS, json=body["events"][0])).json()
    assert row["capture_mode"] == "snapshot"
    update = session | dict(
        post_id="42",
        comment_id=row["id"],
        external_comment_id="1",
        edited_text="changed",
        dm_state="replied",
        deleted=True,
    )
    path = COMMENTS + ":update"
    assert (await client.post(path, json=update | {"post_id": "4"})).status_code == 409
    saved = (await client.post(path, json=update)).json()
    assert saved["text"] == "item" and saved["edited_text"] == "changed"
    assert saved["dm_state"] == "replied" and saved["external_comment_id"] == "1"
    assert saved["deleted_at"] == "1970-01-01T00:00:50Z"
    conflict = await client.post(path, json=update | {"external_comment_id": "3"})
    assert conflict.status_code == 409
    assert (await client.post(COMMENTS, json=event(session, "1"))).json() == saved


async def test_queue_controls(client, monkeypatch):
    # Hold the worker so this test exercises cancellation after countdown, before claim.
    monkeypatch.setattr("app.printing.worker.PrintWorker.candidate", lambda self, c: None)
    session = (await client.post(ATTACH, json=attach())).json()
    comment = (await client.post(COMMENTS, json=event(session, "1"))).json()
    path = f"/api/v1/comments/{comment['id']}/trigger"
    control = {"schema_version": 1}
    intent = control | dict(do_print=True, do_dm=False, idempotency_key="print-a")
    disabled = await client.post(path, json=intent | {"do_dm": True})
    assert disabled.json()["error"]["code"] == "SELECTOR_PROFILE_NOT_APPROVED"
    job = (await client.post(path, json=intent)).json()
    assert job["run_at"] == 55
    assert (await client.post(path, json=intent)).json() == job
    another = intent | {"idempotency_key": "print-b"}
    conflict = await client.post(path, json=another)
    assert (
        conflict.status_code == 409 and conflict.json()["error"]["code"] == "ACTIVE_ACTION_EXISTS"
    )
    assert (await client.post("/api/v1/pause", json=control)).json()["global_pause"]
    assert (await client.post(path, json=another)).json()["error"]["code"] == "PAUSED"
    cancel = f"/api/v1/jobs/{job['job_id']}/cancel"
    assert (await client.post(cancel, json=control)).json()["cancelled"] == [
        job["actions"][0]["id"]
    ]
    assert not (await client.post("/api/v1/resume", json=control)).json()["global_pause"]
    retry = (await client.post(path, json=another)).json()
    action = retry["actions"][0]["id"]
    app.state.clock.advance(6)
    async with asyncio.timeout(4):
        while True:
            status = (await client.post(path, json=another)).json()["run_at"]
            assert status == 55
            running = await app.state.db.read(
                lambda c: c.exec_driver_sql(
                    "SELECT status FROM jobs WHERE id=?", (retry["job_id"],)
                ).scalar_one()
            )
            if running == "RUNNING":
                break
            await asyncio.sleep(0.05)
    assert (await client.post(f"/api/v1/actions/{action}/cancel", json=control)).json()[
        "cancelled"
    ] == [action]


async def test_feed_and_snapshot_visibility(client):
    session = (await client.post(ATTACH, json=attach())).json()
    first = event(session, "10")
    created = (await client.post(COMMENTS, json=first)).json()
    await client.post(COMMENTS, json=event(session, "20"))
    page = (await client.get("/api/v1/comments?limit=1")).json()
    assert page["comments"][0]["seq"] == 2
    older = (await client.get("/api/v1/comments", params={"cursor": page["next_cursor"]})).json()
    assert older["comments"][0]["id"] == created["id"]
    session = (await client.post(ATTACH, json=attach(2, takeover=True))).json()
    url = f"/api/v1/comments/{created['id']}"
    assert not (await client.get(url)).json()["current_session"]
    response = await client.post(
        f"/api/v1/streams/{session['stream_id']}/snapshot",
        json=scoped(session) | {"post_id": "42", "events": [event(session, "10")]},
    )
    assert response.json()["known"] == 1
    assert (await client.get(url)).json()["current_session"]
    assert (await client.get("/api/v1/comments?cursor=invalid")).status_code == 422
