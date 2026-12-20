import asyncio
import sqlite3
from pathlib import Path
from threading import Event

import pytest
from sqlalchemy.exc import IntegrityError, OperationalError

from app.db import Database, migrate


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path)
    await database.open()
    try:
        yield database
    finally:
        await database.close()


SCHEMA = """
SELECT type, name, tbl_name, sql FROM sqlite_schema
WHERE name NOT LIKE 'sqlite_%' AND tbl_name != 'alembic_version'
ORDER BY type, name
"""


@pytest.fixture
def expected():
    ref = sqlite3.connect(":memory:")
    try:
        ref.executescript(Path("docs/schema.reference.sql").read_text(encoding="utf8"))
        return ref.execute(SCHEMA).fetchall()
    finally:
        ref.close()


async def test_reference_and_rollback(db, expected):
    def schema(c):
        return c.exec_driver_sql(SCHEMA).all()

    assert await db.read(schema) == expected
    await db.write(lambda c: migrate(c, downgrade=True))
    assert await db.read(schema) == []
    await db.write(migrate)
    assert await db.read(schema) == expected


async def test_connections(db):
    def settings(c):
        return [
            c.exec_driver_sql(f"PRAGMA {k}").scalar_one()
            for k in ("journal_mode", "foreign_keys", "busy_timeout", "query_only")
        ]

    assert await db.write(settings) == ["wal", 1, 5000, 0]
    assert await db.read(settings) == ["wal", 1, 5000, 1]
    with pytest.raises(OperationalError):
        await db.read(lambda c: c.exec_driver_sql("DELETE FROM settings"))


async def test_search(db):
    def seed(c):
        c.exec_driver_sql("""INSERT INTO streams(id,post_url,post_id,status,started_at)
            VALUES ('s','synthetic','1','ACTIVE','2026-01-01T00:00:00Z')""")
        c.exec_driver_sql("""INSERT INTO capture_sessions(id,stream_id,started_at)
            VALUES ('session','s','2026-01-01T00:00:00Z')""")
        c.exec_driver_sql("""INSERT INTO comments(stream_id,session_id,seq,client_event_id,
            fingerprint,occurrence_index,author_name,author_key,text,capture_mode,captured_at)
            VALUES ('s','session',1,'event','fp',1,'Alpha','a','green','live',
            '2026-01-01T00:00:00Z')""")

    async def matches(term):
        return await db.read(
            lambda c: (
                c.exec_driver_sql(
                    "SELECT rowid FROM comments_fts WHERE comments_fts MATCH ?", (term,)
                )
                .scalars()
                .all()
            )
        )

    await db.write(seed)
    assert await matches("green AND Alpha") == [1]
    await db.write(
        lambda c: c.exec_driver_sql("UPDATE comments SET text='blue',author_name='Beta'")
    )
    assert await matches("green OR Alpha") == []
    assert await matches("blue AND Beta") == [1]
    await db.write(lambda c: c.exec_driver_sql("DELETE FROM comments"))
    assert await matches("blue OR Beta") == []


INSERT = "INSERT INTO settings VALUES (?, '1', '2026-01-01T00:00:00Z')"


async def test_rollback_and_serial_writes(db):
    def conflict(c):
        c.exec_driver_sql(INSERT, ("same",))
        c.exec_driver_sql(INSERT, ("same",))

    with pytest.raises(IntegrityError):
        await db.write(conflict)

    async def insert(i):
        await db.write(lambda c: c.exec_driver_sql(INSERT, (str(i),)))

    await asyncio.gather(*(insert(i) for i in range(30)))
    assert (
        await db.read(lambda c: c.exec_driver_sql("SELECT count(*) FROM settings").scalar()) == 30
    )


async def test_cancel_during_write(db):
    entered, release = Event(), Event()

    def slow(c):
        c.exec_driver_sql(INSERT, ("first",))
        entered.set()
        assert release.wait(5)

    first = asyncio.create_task(db.write(slow))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        first.cancel()
        second = asyncio.create_task(db.write(lambda c: c.exec_driver_sql(INSERT, ("second",))))
        assert (
            await db.read(lambda c: c.exec_driver_sql("SELECT count(*) FROM settings").scalar())
            == 0
        )
        assert not second.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await first
    await second


async def test_worker_guard_and_backup(db, tmp_path):
    other = Database(tmp_path)
    with pytest.raises(RuntimeError, match="worker lock"):
        await other.open()
    await db.write(lambda c: c.exec_driver_sql(INSERT, ("saved",)))
    await db.close()
    await other.open()
    try:
        backup = sqlite3.connect(next(tmp_path.glob("hub-backup-*.db")))
        try:
            assert backup.execute("SELECT key FROM settings").fetchone() == ("saved",)
        finally:
            backup.close()
    finally:
        await other.close()
