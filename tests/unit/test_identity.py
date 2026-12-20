from uuid import uuid4

import pytest

from app.core.clock import FakeClock
from app.core.identity import Identity, fingerprint
from app.db import Database
from app.schemas import CommentIngest


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path)
    await database.open()
    try:
        yield database
    finally:
        await database.close()


def stream(c):
    video, session = uuid4(), uuid4()
    c.exec_driver_sql(
        """INSERT INTO streams(id,post_url,post_id,status,started_at)
        VALUES (?,'synthetic','1','ACTIVE','1970-01-01T00:00:00Z')""",
        (str(video),),
    )
    c.exec_driver_sql(
        """INSERT INTO capture_sessions(id,stream_id,started_at)
        VALUES (?,?,'1970-01-01T00:00:00Z')""",
        (str(session), str(video)),
    )

    def event(external=None, body="same", **kw):
        return CommentIngest(
            schema_version=1,
            stream_id=video,
            session_id=session,
            client_event_id=uuid4(),
            capture_mode="live",
            external_comment_id=external,
            author_key="synthetic",
            author_name="Buyer",
            text=body,
            has_attachment=False,
            dm_state="none",
            selector_profile="synthetic",
            **kw,
        )

    return event


def rows(c):
    return c.exec_driver_sql("SELECT * FROM comments ORDER BY id").all()


async def test_live_replay_repeated_text_and_scope(db):
    def check(c):
        event = stream(c)
        ids = Identity(c, FakeClock())
        a = event()
        first = ids.ingest(a)
        assert first.created
        replay = ids.ingest(a.model_copy(update={"video_offset_sec": 32}))
        assert not replay.created and replay.comment_id == first.comment_id
        assert ids.ingest(event(video_offset_sec=4, posted_at_raw="invalid")).created
        assert ids.ingest(event()).created
        stored = rows(c)
        assert [r.occurrence_index for r in stored] == [1, 2, 3]
        assert {r.fingerprint for r in stored} == {fingerprint("synthetic", "same")}
        assert [r.seq for r in stored] == [1, 2, 3]
        other = stream(c)
        assert ids.ingest(other("100")).created
        assert rows(c)[-1].seq == 1
        with pytest.raises(ValueError, match="CLIENT_EVENT_CONFLICT"):
            ids.ingest(other().model_copy(update={"client_event_id": a.client_event_id}))

    await db.write(check)


async def test_adoption_and_conflict(db):
    def check(c):
        event = stream(c)
        ids = Identity(c, FakeClock())
        original = ids.ingest(event(body="  a  b "))
        exact = ids.ingest(event("101", "a b", video_offset_sec=42))
        assert exact.comment_id == original.comment_id and not exact.created
        assert ids.ingest(event("101", "edited")) == exact
        orphan = ids.ingest(event(body="a b"))
        video = rows(c)[0].stream_id
        ids.adopt(video, orphan.comment_id, "101")
        a, b = rows(c)
        assert a.external_comment_id == "101" and a.text == "  a  b "
        assert b.external_comment_id is None and b.possible_duplicate_of == a.id
        ids.adopt(video, b.id, "102")
        assert rows(c)[1].possible_duplicate_of is None
        with pytest.raises(ValueError, match="ADOPTION_CONFLICT"):
            ids.adopt(video, a.id, "103")
        assert ids.ingest(stream(c)("101")).created

    await db.write(check)


async def test_multiple_orphans(db):
    def check(c):
        event = stream(c)
        ids = Identity(c, FakeClock())
        first = ids.ingest(event())
        ids.ingest(event())
        assert ids.ingest(event("7")).created
        assert rows(c)[2].possible_duplicate_of == first.comment_id
        assert not ids.ingest(event("7")).created

    await db.write(check)


async def test_reload_80(db):
    def check(c):
        event = stream(c)
        ids = Identity(c, FakeClock())
        for i in range(60):
            ids.ingest(event(str(i)))
        session = uuid4()
        c.exec_driver_sql(
            """INSERT INTO capture_sessions(id,stream_id,started_at)
               VALUES (?,?,'1970-01-01T00:01:00Z')""",
            (str(session), str(event().stream_id)),
        )

        def event_after_reload(external, **kwargs):
            return event(external, **kwargs).model_copy(update={"session_id": session})

        snapshot = ids.snapshot([event_after_reload(str(i), video_offset_sec=i) for i in range(80)])
        assert (snapshot.inserted, snapshot.known) == (20, 60)
        again = ids.snapshot([event_after_reload(str(i), posted_at_raw="later") for i in range(80)])
        assert again.inserted == 0
        stored = rows(c)
        assert [r.external_comment_id for r in stored] == list(map(str, range(80)))
        assert [r.capture_mode for r in stored] == ["live"] * 60 + ["snapshot"] * 20
        assert all(r.session_id == str(session) for r in stored[60:])

    await db.write(check)


async def test_fallback_multiset_and_order(db):
    def check(c):
        event = stream(c)
        ids = Identity(c, FakeClock())
        first = ids.ingest(event())
        batch = [event(video_offset_sec=10), event(body="different"), event(), event()]
        result = ids.snapshot(batch)
        assert [m.created for m in result.matches] == [False, True, True, True]
        assert ids.snapshot(batch).inserted == 0
        assert ids.snapshot([event(), event(), event()]).inserted == 0
        stored = rows(c)
        assert [r.client_event_id for r in stored[1:]] == [
            str(e.client_event_id) for e in batch[1:]
        ]
        assert [r.possible_duplicate_of for r in stored[2:]] == [first.comment_id] * 2

    await db.write(check)


async def test_mixed_snapshot_reserves_ids_and_handles_retries(db):
    def check(c):
        event = stream(c)
        ids = Identity(c, FakeClock())
        original = ids.ingest(event("90"))
        fallback = event()
        result = ids.snapshot([fallback, event("90"), fallback, event("91"), event("91")])
        assert result.inserted == 2
        assert result.matches[0].comment_id == result.matches[2].comment_id != original.comment_id
        assert result.matches[3].comment_id == result.matches[4].comment_id
        assert ids.snapshot([event("90"), event(), event("91")]).inserted == 0
        assert len(rows(c)) == 3

    await db.write(check)


async def test_snapshot_adoption(db):
    def check(c):
        event = stream(c)
        ids = Identity(c, FakeClock())
        ids.ingest(event())
        result = ids.snapshot([event("9"), event("9")])
        assert result.inserted == 0
        assert rows(c)[0].external_comment_id == "9"
        with pytest.raises(ValueError, match="MIXED_SNAPSHOT"):
            ids.snapshot([event(), stream(c)()])

    await db.write(check)
