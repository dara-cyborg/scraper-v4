from uuid import uuid4

import pytest

from app.api.v1.jobs import fake_enabled
from app.core.scheduler import Scheduler
from app.executors.dm.fake import FakeDMWorker
from app.main import app


async def advance(seconds):
    app.state.clock.advance(seconds)
    await app.state.db.write(lambda c: Scheduler(c, app.state.clock).tick())


async def row():
    return await app.state.db.read(
        lambda c: c.exec_driver_sql("""
        SELECT a.*,j.status AS job_status FROM job_actions a JOIN jobs j ON j.id=a.job_id
    """).one()
    )


@pytest.fixture
async def worker(client, monkeypatch):
    monkeypatch.setitem(app.dependency_overrides, fake_enabled, lambda: True)
    session = (
        await client.post(
            "/api/v1/streams:attach",
            json=dict(
                schema_version=1,
                post_url="https://www.facebook.com/synthetic/videos/42/",
                tab_id=1,
                extension_version="test",
                selector_profile="fake",
            ),
        )
    ).json()
    comment = (
        await client.post(
            "/api/v1/events/comments",
            json=session
            | dict(
                client_event_id=str(uuid4()),
                capture_mode="live",
                post_id="42",
                external_comment_id="900",
                author_key="synthetic",
                author_name="Buyer",
                text="item",
                has_attachment=False,
                dm_state="available",
                selector_profile="fake",
            ),
        )
    ).json()
    response = await client.post(
        f"/api/v1/comments/{comment['id']}/trigger",
        json=dict(schema_version=1, do_dm=True, do_print=False, idempotency_key="fake-intent"),
    )
    response.raise_for_status()
    await advance(5)
    fake = FakeDMWorker(client, session)
    assert await fake.claim()
    assert fake.claimed["rendered_text"] == response.json()["dm_preview"]
    return fake


@pytest.mark.parametrize(
    "code",
    [
        "DIALOG_TIMEOUT",
        "COMPOSER_TIMEOUT",
        "COMPOSER_MISMATCH",
        "NODE_NOT_READY",
        "TAB_BUSY",
        "REHYDRATE_TIMEOUT",
    ],
)
async def test_backoff(worker, code):
    for delay in (5, 15):
        result = await worker.attempt("failed_known", error=code)
        assert result.json()["status"] == "PENDING"
        assert not worker.dialog_open
        await advance(delay - 1)
        assert not await worker.claim()
        await advance(1)
        assert await worker.claim()
    result = await worker.attempt("failed_known", error=code)
    assert result.json()["status"] == "FAILED"
    assert (await row()).attempts == 3 and not worker.sends


@pytest.mark.parametrize(
    "code",
    [
        "DM_UNAVAILABLE",
        "ALREADY_REPLIED",
        "COMMENT_NODE_GONE",
        "ID_MISMATCH",
        "DIALOG_MISMATCH",
        "SELECTOR_MISMATCH",
        "AMBIGUOUS_BUTTON",
        "BLOCKED_BY_PLATFORM",
    ],
)
async def test_nonretryable(worker, code):
    result = await worker.attempt("failed_known", error=code)
    expected = "SKIPPED" if code in ("DM_UNAVAILABLE", "ALREADY_REPLIED") else "FAILED"
    assert result.json()["status"] == expected
    assert not worker.sends
    if code == "BLOCKED_BY_PLATFORM":
        assert (
            await app.state.db.read(
                lambda c: c.exec_driver_sql(
                    "SELECT value_json FROM settings WHERE key='global_pause'"
                ).scalar_one()
            )
            == "true"
        )
    await advance(20)
    assert not await worker.claim()


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ({}, "DONE"),
        ({"closed": False}, "UNKNOWN"),
        ({"flipped": False}, "UNKNOWN"),
        ({"outcome": "sent_unconfirmed"}, "UNKNOWN"),
        ({"outcome": "failed_known", "error": "SEND_FAILED", "after_send": True}, "FAILED"),
        ({"outcome": "failed_known", "error": "DIALOG_TIMEOUT", "after_send": True}, "UNKNOWN"),
    ],
)
async def test_after_send(worker, options, expected):
    result = await worker.attempt(**options)
    assert result.json()["status"] == expected
    assert (await row()).job_status == expected
    assert (await worker.post("release")).status_code == 409
    await advance(50)
    assert not await worker.claim() and len(worker.sends) == 1


async def test_pause(worker):
    await worker.client.post("/api/v1/pause", json={"schema_version": 1})
    result = await worker.attempt()
    assert result.status_code == 409 and result.json()["error"]["code"] == "PAUSED"
    assert not worker.sends and not worker.dialog_open
    assert (await row()).attempts == 0
    assert not await worker.claim()


async def test_renew_and_no_checkpoint(worker):
    assert (await worker.post("ack", outcome="sent_confirmed")).status_code == 409
    for _ in range(5):
        await advance(15)
        assert (await worker.post("renew")).status_code == 200
    await advance(15)
    assert (await worker.post("renew")).status_code == 409
    assert (await worker.attempt()).status_code == 409 and not worker.sends


async def test_attempt_limit_after_checkpoint(worker):
    await worker.attempt(crash=True)
    for _ in range(7):
        await advance(15)
        result = await worker.post("renew")
        assert result.json()["lease_expires_at"] == min(app.state.clock.now() + 45, 175)
    await advance(15)
    assert (await worker.post("renew")).status_code == 409
    assert (await row()).status == "UNKNOWN"
    assert len(worker.sends) == 1


@pytest.mark.parametrize("sent", [True, False])
async def test_crash_and_late_ack(worker, sent):
    await worker.attempt(crash=True)
    await advance(46)
    assert (await row()).status == "UNKNOWN"
    other = FakeDMWorker(worker.client, worker.session)
    await advance(15)
    assert not await other.claim()
    data = (
        dict(outcome="sent_confirmed", evidence=dict(dialog_closed=True, see_response=True))
        if sent
        else dict(outcome="failed_known", error_code="SEND_FAILED")
    )
    invalid = await worker.post("ack", lease_token=str(uuid4()), **data)
    assert invalid.status_code == 409 and invalid.json()["error"]["code"] == "LEASE_LOST"
    result = await worker.post("ack", **data)
    assert result.json()["reconciled"]
    assert (await row()).job_status == ("DONE" if sent else "FAILED")
    assert (await worker.post("ack", **data)).status_code == 409
    assert len(worker.sends) == 1 and not other.sends


@pytest.mark.parametrize("decision", ["mark_sent", "mark_not_sent", "evidence"])
async def test_resolution_while_paused(worker, decision):
    await worker.attempt("sent_unconfirmed")
    await worker.client.post("/api/v1/pause", json={"schema_version": 1})
    if decision == "evidence":
        result = await worker.client.post(
            "/api/v1/events/comments:update",
            json=worker.session
            | dict(post_id="42", comment_id=worker.claimed["comment_id"], dm_state="replied"),
        )
    else:
        result = await worker.client.post(
            f"/api/v1/actions/{worker.claimed['action_id']}/resolve",
            json=dict(schema_version=1, decision=decision),
        )
    result.raise_for_status()
    saved = await row()
    assert saved.resolved_by == ("evidence:see_response" if decision == "evidence" else "operator")
    assert saved.job_status == ("FAILED" if decision == "mark_not_sent" else "DONE")
    counts = await app.state.db.read(
        lambda c: c.exec_driver_sql("""
        SELECT (SELECT count(*) FROM audit_log),(SELECT count(*) FROM alerts WHERE acknowledged=0)
    """).one()
    )
    assert counts == (1, int(decision == "mark_not_sent"))


async def test_takeover_invalidates_checkpoint(worker):
    takeover = await worker.client.post(
        "/api/v1/streams:attach",
        json=dict(
            schema_version=1,
            post_url="https://www.facebook.com/synthetic/videos/42/",
            tab_id=2,
            extension_version="test",
            selector_profile="fake",
            takeover=True,
        ),
    )
    takeover.raise_for_status()
    assert (
        await worker.post("checkpoint", **takeover.json(), stage="about_to_send")
    ).status_code == 409
    assert (await worker.attempt()).status_code == 409
    assert not worker.sends


async def test_reply_before_send(worker):
    response = await worker.client.post(
        "/api/v1/events/comments:update",
        json=worker.session
        | dict(post_id="42", comment_id=worker.claimed["comment_id"], dm_state="replied"),
    )
    response.raise_for_status()
    assert (await worker.attempt()).status_code == 409
    assert not worker.sends


async def test_pause_after_checkpoint_allows_ack(worker):
    await worker.attempt(crash=True)
    await worker.client.post("/api/v1/pause", json={"schema_version": 1})
    ack = await worker.post(
        "ack", outcome="sent_confirmed", evidence=dict(dialog_closed=True, see_response=True)
    )
    assert ack.json()["status"] == "DONE"


async def test_retention_keeps_unresolved_dm(worker):
    await worker.attempt("sent_unconfirmed")
    session = worker.session
    response = await worker.client.post(
        f"/api/v1/streams/{session['stream_id']}/end",
        json={"schema_version": 1, "session_id": session["session_id"]},
    )
    response.raise_for_status()
    app.state.clock.advance(31 * 86400)
    result = await worker.client.post("/api/v1/admin/purge", json={"schema_version": 1})
    assert result.json()["purged_streams"] == 0
    assert (await row()).status == "UNKNOWN"
