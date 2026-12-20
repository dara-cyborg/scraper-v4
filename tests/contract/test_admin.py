import csv
import io
from uuid import uuid4

import pytest

from app.core.health import observe
from app.core.intent import QueueError, render
from app.main import app

V = {"schema_version": 1}
API = "/api/v1"


@pytest.fixture
async def session(client):
    r = await client.post(
        API + "/streams:attach",
        json=V
        | dict(
            tab_id=1,
            extension_version="fake",
            selector_profile="synthetic",
            post_url="https://www.facebook.com/synthetic/videos/10/",
        ),
    )
    return r.json()


async def test_health(client, session):
    clock = app.state.clock

    async def pulse(**fields):
        response = await client.post(
            f"{API}/streams/{session['stream_id']}/heartbeat",
            json=V | dict(session_id=session["session_id"], visible_comment_nodes=5) | fields,
        )
        return response.json()["state"]

    assert await pulse() == "OK"
    clock.advance(16)
    assert await app.state.db.write(lambda c: observe(c, clock.now())) == "EXT_OFFLINE"
    assert await pulse(tab_state="frozen") == "TAB_DISCARDED"
    assert await pulse(sort_newest=False) == "SORT_NOT_NEWEST"
    assert await pulse(external_id_rate=0.89) == "SELECTOR_DRIFT"
    assert await pulse(visible_comment_nodes=0) == "OK"
    for _ in range(7):
        clock.advance(5)
        state = await pulse(visible_comment_nodes=0)
    assert state == "SELECTORS_BROKEN"
    clock.advance(120)
    assert await pulse() == "CAPTURE_STALLED"
    assert await pulse(last_comment_seen_at=clock.now()) == "OK"
    assert await pulse(selector_stats={"node": {"0": 4, "1": 1}}) == "OK"
    assert await pulse(selector_stats={"node": {"2": 1}}) == "SELECTOR_DRIFT"
    clock.advance(301)
    assert await pulse(last_comment_seen_at=clock.now()) == "OK"
    alerts = (await client.get(API + "/alerts")).json()["alerts"]
    assert len(alerts) == 6
    drift = next(a for a in alerts if a["code"] == "SELECTOR_DRIFT")
    assert drift["count"] == 2
    assert (await client.post(f"{API}/alerts/{drift['id']}/ack", json=V)).json()["acknowledged"]
    first = (await client.get(API + "/alerts?limit=1")).json()
    second = (await client.get(API + "/alerts", params={"cursor": first["next_cursor"]})).json()
    assert len(second["alerts"]) == 5
    assert any(a["acknowledged"] for a in first["alerts"] + second["alerts"])


async def test_settings(client):
    url = API + "/settings"
    defaults = (await client.get(url)).json()
    assert defaults["settings"]["retention_days"] == 30
    for change in (
        {"dm_enabled": True},
        {"global_pause": False},
        {"dm_daily_cap": -1},
        {"cancel_window_sec": True},
        {"dm_template": "{author_name.__class__}"},
        {"dm_template": "https://example.invalid"},
        {"retention_days": -1},
    ):
        assert (await client.put(url, json=V | {"settings": change})).status_code == 422
    assert (await client.get(url)).json() == defaults
    values = {"dm_template": "Item {receipt_no}", "action_expiry_sec.dm": 50}
    assert (await client.put(url, json=V | {"settings": values})).status_code == 200
    result = (await client.get(url)).json()
    assert all(result["settings"][k] == v for k, v in values.items())
    assert not result["dm_enabled"]


def test_template():
    assert (
        render(
            "{author_first_name} {comment_text} {receipt_no}",
            "A B",
            "X\r\nhttps://example.invalid \x00 {author_name} www.example.invalid",
            3,
        )
        == "A X {author_name} 3"
    )
    assert render("{author_name}", "a" * 61, "", 1) == "a" * 59 + "\u2026"
    assert render("{comment_text}", "", "a" * 201, 1) == "a" * 199 + "\u2026"
    with pytest.raises(QueueError):
        render("{unknown}", "", "", 1)


async def test_privacy_and_retention(client, session):
    body = session | dict(
        client_event_id=str(uuid4()),
        capture_mode="live",
        post_id="10",
        author_key="fake_key",
        author_name="Synthetic Buyer",
        text="=item,42",
        has_attachment=False,
        dm_state="none",
        selector_profile="synthetic",
    )
    assert (await client.post(API + "/events/comments", json=body)).status_code == 201
    csv_data = await client.get(API + "/admin/export")
    rows = list(csv.DictReader(io.StringIO(csv_data.content.decode("utf-8-sig"))))
    assert rows[0]["comment"] == "'=item,42"
    diagnostic = await client.get(API + "/admin/diagnostics")
    assert diagnostic.json()["counts"]["comments"] == 1
    for value in ("Synthetic Buyer", "fake_key", "item,42", body["client_event_id"], "synthetic"):
        assert value not in diagnostic.text

    async def purge():
        return (await client.post(API + "/admin/purge", json=V)).json()["purged_streams"]

    clock = app.state.clock
    clock.advance(31 * 86400)
    assert await purge() == 0
    await client.post(
        f"{API}/streams/{session['stream_id']}/end", json=V | {"session_id": session["session_id"]}
    )
    assert await purge() == 0
    await client.put(API + "/settings", json=V | {"settings": {"retention_days": 0}})
    clock.advance(31 * 86400)
    assert await purge() == 0
    await client.put(API + "/settings", json=V | {"settings": {"retention_days": 30}})
    assert await purge() == 1
    assert (await client.get(API + "/admin/diagnostics")).json()["counts"]["comments"] == 0


async def test_sheet_endpoint(client):
    from io import BytesIO

    from PIL import Image

    response = await client.post("/api/v1/printers/html_preview/test", json={"schema_version": 1})
    assert response.headers["content-type"] == "image/png"
    with Image.open(BytesIO(response.content)) as image:
        assert image.mode == "1" and image.width == 384
    html = await client.post(
        "/api/v1/printers/html_preview/test",
        json={"schema_version": 1},
        headers={"Accept": "text/html"},
    )
    assert html.headers["content-type"].startswith("text/html")
    assert 'width="58mm"' in html.text and 'viewBox="0 0 384 ' in html.text
