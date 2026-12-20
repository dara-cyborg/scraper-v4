import asyncio
import json
import sys
from uuid import uuid4

import pytest

from app.core.clock import FakeClock
from app.core.intent import QueueError, settings
from app.core.job_state import Action, JobState
from app.core.scheduler import Scheduler
from app.db import Database
from app.schemas import Trigger


def seed(c, count=6):
    c.exec_driver_sql("""INSERT INTO streams
            (id,post_url,post_id,status,started_at,active_session_id)
        VALUES ('s','synthetic','1','ACTIVE','1970-01-01T00:00:00Z','tab')""")
    c.exec_driver_sql("""INSERT INTO capture_sessions(id,stream_id,started_at)
        VALUES ('tab','s','1970-01-01T00:00:00Z')""")
    c.exec_driver_sql(
        """INSERT INTO comments(stream_id,session_id,seq,client_event_id,
        fingerprint,occurrence_index,author_name,author_key,text,capture_mode,captured_at,dm_state)
        VALUES ('s','tab',?,?,'fp',?,'buyer','a','item','live','1970-01-01T00:00:00Z','available')
    """,
        [(i, str(uuid4()), i) for i in range(1, count + 1)],
    )


def queue(state, i=1, dm=True, printer=False):
    request = Trigger(schema_version=1, do_print=printer, do_dm=dm, idempotency_key=str(uuid4()))
    return state.trigger(i, request, fake_dm=True)


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path)
    await database.open()
    try:
        await database.write(seed)
        yield database
    finally:
        await database.close()


def dm(scheduler):
    return scheduler.claim_next("dm", "fake", "s", "tab")


async def test_pause_and_expiry(db):
    def check(c):
        clock = FakeClock(100)
        scheduler = Scheduler(c, clock)
        state = scheduler.state
        job = queue(state, printer=True)
        assert job["dm_preview"] == "Hi buyer, thanks for your order! We'll confirm shortly."
        assert job["run_at"] == 105
        clock.advance(3)
        state.pause()
        clock.advance(100)
        state.pause()
        scheduler.tick()
        assert not dm(scheduler)
        state.resume()
        state.resume()
        updated = state.preview(job["job_id"])
        assert updated["run_at"] == 208
        assert [a["expires_at"] for a in updated["actions"]] == [295, 505]
        clock.advance(5)
        scheduler.tick()
        clock.advance(87)
        assert not dm(scheduler)
        scheduler.tick()
        assert state.preview(job["job_id"])["actions"][0]["status"] == "EXPIRED"
        assert state.cancel(job=job["job_id"]) == {
            "schema_version": 1,
            "cancelled": [2],
            "not_cancelled": [1],
        }

    await db.write(check)


@pytest.mark.parametrize("checkpoint", [True, False])
@pytest.mark.parametrize("boot", [True, False])
async def test_recovery(db, checkpoint, boot):
    def check(c):
        clock = FakeClock()
        scheduler = Scheduler(c, clock)
        state = scheduler.state
        job = queue(state, printer=True)
        clock.advance(5)
        scheduler.tick()
        action, token = dm(scheduler)
        assert scheduler.claim_next("print", "fake", "s")
        if checkpoint:
            assert state.checkpoint(action, token, stream="s", session="tab")
        if boot:
            scheduler.recover()
        else:
            clock.advance(45)
            scheduler.tick()
        actions = state.preview(job["job_id"])["actions"]
        assert actions[1]["status"] == "UNKNOWN"
        assert actions[0]["status"] == ("UNKNOWN" if checkpoint else "PENDING")
        assert not dm(scheduler)
        clock.advance(5)
        assert bool(dm(scheduler)) == (not checkpoint)

    await db.write(check)


async def test_paused_restart_and_stale(db):
    def check(c):
        clock = FakeClock()
        scheduler = Scheduler(c, clock)
        state = scheduler.state
        queue(state)
        queue(state, 2)
        clock.advance(5)
        scheduler.tick()
        assert dm(scheduler)
        state.pause()
        clock.advance(100)
        scheduler.recover()
        assert settings(c)["global_pause"]
        assert c.exec_driver_sql("SELECT sum(attempts) FROM job_actions").scalar_one() == 0
        state.resume()
        assert not dm(scheduler)
        clock.advance(5)
        assert dm(scheduler)
        stale = queue(state, 3)
        clock.advance(91)
        scheduler.recover()
        assert state.preview(stale["job_id"])["actions"][0]["status"] == "CANCELLED"
        assert c.exec_driver_sql(
            "SELECT action_id FROM alerts WHERE code='EXPIRED_WHILE_DOWN' ORDER BY action_id"
        ).scalars().all() == [1, 2, 3]

    await db.write(check)


async def test_pacing_cap_and_auto_pause(db):
    def check(c):
        clock = FakeClock(100)
        scheduler = Scheduler(c, clock)
        state = scheduler.state
        state._put("dm_daily_cap", 1)
        for i in range(1, 6):
            queue(state, i)
        clock.advance(5)
        scheduler.tick()
        action, token = dm(scheduler)
        assert not dm(scheduler)
        assert state.checkpoint(action, token, stream="s", session="tab")
        assert state.finish(action, token, Action.DONE)
        assert 113 <= settings(c)["dm_next_at"] <= 117
        clock.advance(12)
        assert not dm(scheduler)
        state._put("dm_daily_cap", 200)
        for _ in range(3):
            action, token = dm(scheduler)
            assert state.finish(action, token, Action.FAILED)
            assert not dm(scheduler)
            clock.advance(12)
        assert settings(c)["global_pause"]
        assert not dm(scheduler)
        state.resume()
        clock.advance(5)
        assert dm(scheduler)

    await db.write(check)


async def test_conflict_atomic_and_snapshot(db):
    def check(c):
        state = JobState(c, FakeClock())
        queue(state, dm=False, printer=True)
        with pytest.raises(QueueError, match="ACTIVE_ACTION_EXISTS"):
            queue(state, printer=True)
        assert c.exec_driver_sql("SELECT count(*) FROM job_actions").scalar_one() == 1
        value = c.exec_driver_sql("SELECT payload_json FROM job_actions").scalar_one()
        assert json.loads(value)["printer_id"] == "html_preview"

    await db.write(check)


async def test_cancel_vs_claim_1000(tmp_path):
    database = Database(tmp_path)
    await database.open()
    clock = FakeClock()

    def prepare(c):
        seed(c, 1000)
        scheduler = Scheduler(c, clock)
        for i in range(1, 1001):
            queue(scheduler.state, i, dm=False, printer=True)
        clock.advance(6)
        scheduler.tick()

    def claim(c, i):
        state = JobState(c, clock)
        token = state.claim(i, "fake", stream="s")
        if token:
            assert state.finish(i, token, Action.DONE)
        return bool(token)

    def cancel(c, i):
        return bool(JobState(c, clock).cancel(action=i)["cancelled"])

    try:
        await database.write(prepare)
        for i in range(1, 1001):
            operations = (claim, cancel) if i % 2 else (cancel, claim)
            results = await asyncio.gather(
                *(database.write(lambda c, op=op, i=i: op(c, i)) for op in operations)
            )
            assert sum(results) == 1
    finally:
        await database.close()


async def test_killed_process(tmp_path):
    database = Database(tmp_path)
    await database.open()
    await database.write(seed)
    await database.close()
    script = """
import asyncio,sys
from pathlib import Path
from backend.app.db import Database
from backend.app.core.clock import FakeClock
from backend.app.core.job_state import JobState
from backend.app.schemas import Trigger
async def main():
    db=Database(Path(sys.argv[1]))
    await db.open()
    req=Trigger(schema_version=1,do_print=True,do_dm=False,idempotency_key="test")
    await db.write(lambda c: JobState(c,FakeClock(100)).trigger(1,req))
    print("queued",flush=True)
    await asyncio.Event().wait()
asyncio.run(main())
"""
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c", script, str(tmp_path), stdout=asyncio.subprocess.PIPE
    )
    try:
        assert (await asyncio.wait_for(process.stdout.readline(), 20)).strip() == b"queued"
    finally:
        if process.returncode is None:
            process.kill()
        await process.wait()
    await database.open()
    try:
        await database.write(lambda c: Scheduler(c, FakeClock(103)).recover())
        row = await database.read(
            lambda c: c.exec_driver_sql("SELECT status,run_at FROM jobs").one()
        )
        assert row == ("QUEUED", 108)
    finally:
        await database.close()


async def test_restart_after_long_pause(db):
    def check(c):
        clock = FakeClock(100)
        scheduler = Scheduler(c, clock)
        state = scheduler.state
        job = queue(state)
        clock.advance(2)
        state.pause()
        clock.advance(500)
        state.resume()
        clock.advance(1)
        scheduler.recover()
        recovered = state.preview(job["job_id"])
        assert recovered["run_at"] == 608
        assert recovered["actions"][0]["expires_at"] == 695
        assert recovered["actions"][0]["status"] == "PENDING"
        assert not dm(scheduler)
        clock.advance(5)
        scheduler.tick()
        assert dm(scheduler)

    await db.write(check)


async def test_serial_print_and_partial_cancel(db):
    def check(c):
        clock = FakeClock()
        scheduler = Scheduler(c, clock)
        state = scheduler.state
        job = queue(state, printer=True)
        queue(state, 2, dm=False, printer=True)
        clock.advance(5)
        scheduler.tick()
        action, token = scheduler.claim_next("print", "local", "s")
        assert not scheduler.claim_next("print", "local", "s")
        result = state.cancel(job=job["job_id"])
        assert result["not_cancelled"] == [action]
        assert result["cancelled"] == [job["actions"][0]["id"]]
        assert state.finish(action, token, Action.DONE)
        assert scheduler.claim_next("print", "local", "s")

    await db.write(check)


async def test_hundred_prints(tmp_path):
    from app.printing.adapters.fake import FakePrinter
    from app.printing.worker import PrintWorker, render_snapshot

    clock = FakeClock(0)
    db = Database(tmp_path)
    fake = FakePrinter()
    worker = PrintWorker(db, clock, lambda _: fake)

    def prepare(c):
        seed(c, 100)
        state = JobState(c, clock)
        for comment in range(1, 101):
            queue(state, comment, dm=False, printer=True)
        clock.advance(5)
        Scheduler(c, clock).tick()
        return [
            json.loads(r.payload_json)
            for r in c.exec_driver_sql("SELECT payload_json FROM job_actions ORDER BY id")
        ]

    await db.open()
    try:
        payloads = await db.write(prepare)
        for _ in range(100):
            assert await worker.once()
        assert not await worker.once()
        assert len(fake.attempts) == 100
        assert [p["receipt_no"] for p in payloads] == list(range(1, 101))
        for raster, payload in zip(fake.attempts, payloads, strict=True):
            assert raster.tobytes() == render_snapshot(payload).tobytes()
        assert (
            await db.read(
                lambda c: c.exec_driver_sql("""
            SELECT count(*) FROM jobs j JOIN job_actions a ON a.job_id=j.id
            WHERE a.attempts=1 AND a.status='DONE' AND j.status='DONE'
        """).scalar_one()
            )
            == 100
        )
    finally:
        await db.close()


@pytest.mark.parametrize(
    ("sent", "expected", "retry"),
    [(0, "FAILED", True), (7, "UNKNOWN", False), (None, "UNKNOWN", False)],
)
async def test_print_failure_policy(db, sent, expected, retry):
    from app.printing.adapters.base import PrintResult
    from app.printing.adapters.fake import FakePrinter
    from app.printing.worker import PrintWorker

    clock = FakeClock()
    failure = PrintResult(False, "PRINTER_OFFLINE", sent)
    fake = FakePrinter([failure, failure])
    worker = PrintWorker(db, clock, lambda _: fake)
    await db.write(lambda c: queue(JobState(c, clock), dm=False, printer=True))
    clock.advance(5)
    await db.write(lambda c: Scheduler(c, clock).tick())
    assert await worker.once()
    assert not await worker.once()
    clock.advance(5)
    assert await worker.once() == retry
    clock.advance(5)
    assert not await worker.once()
    assert len(fake.attempts) == (2 if retry else 1)
    row = await db.read(
        lambda c: c.exec_driver_sql("""
        SELECT j.status AS job,a.status,a.attempts,a.error_detail,x.code
        FROM jobs j JOIN job_actions a ON a.job_id=j.id JOIN alerts x ON x.action_id=a.id
    """).one()
    )
    assert row.job == row.status == expected
    assert row.attempts == len(fake.attempts)
    assert row.code == "PRINTER_OFFLINE" and json.loads(row.error_detail) == {"bytes_sent": sent}


async def test_retry_preserves_snapshot(db):
    from app.printing.adapters.base import PrintResult
    from app.printing.adapters.fake import FakePrinter
    from app.printing.worker import PrintWorker

    clock = FakeClock()
    fake = FakePrinter([PrintResult(False, "PAPER_OUT", 0)])
    worker = PrintWorker(db, clock, lambda _: fake)
    await db.write(lambda c: queue(JobState(c, clock), dm=False, printer=True))
    clock.advance(5)
    await db.write(lambda c: Scheduler(c, clock).tick())
    assert await worker.once()
    await db.write(lambda c: c.exec_driver_sql("UPDATE comments SET edited_text='different'"))
    clock.advance(5)
    await db.write(lambda c: JobState(c, clock).pause())
    assert not await worker.once()
    await db.write(lambda c: JobState(c, clock).resume())
    clock.advance(5)
    assert await worker.once()
    assert fake.attempts[0].tobytes() == fake.attempts[1].tobytes()
    assert (
        await db.read(lambda c: c.exec_driver_sql("SELECT status FROM jobs").scalar_one()) == "DONE"
    )


async def test_kill_mid_print(tmp_path):
    from app.printing.adapters.fake import FakePrinter
    from app.printing.worker import PrintWorker

    db = Database(tmp_path)
    await db.open()
    await db.write(seed)
    await db.write(lambda c: queue(JobState(c, FakeClock()), dm=False, printer=True))
    await db.close()
    script = """
import asyncio,sys,threading
from pathlib import Path
from backend.app.db import Database
from backend.app.core.clock import FakeClock
from backend.app.core.scheduler import Scheduler
from backend.app.printing.worker import PrintWorker
from backend.app.printing.adapters.fake import FakePrinter
class Blocked(FakePrinter):
    def _write(self,raster,progress):
        progress.sent=8
        print("mid-print",flush=True)
        threading.Event().wait(30)
async def main():
    db=Database(Path(sys.argv[1]))
    await db.open()
    clock=FakeClock(5)
    await db.write(lambda c: Scheduler(c,clock).tick())
    await PrintWorker(db,clock,lambda _:Blocked()).once()
asyncio.run(main())
"""
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c", script, str(tmp_path), stdout=asyncio.subprocess.PIPE
    )
    try:
        assert (await asyncio.wait_for(process.stdout.readline(), 20)).strip() == b"mid-print"
    finally:
        if process.returncode is None:
            process.kill()
        await process.wait()
    await db.open()
    try:
        clock = FakeClock(8)
        await db.write(lambda c: Scheduler(c, clock).recover())
        fake = FakePrinter()
        assert not await PrintWorker(db, clock, lambda _: fake).once()
        assert not fake.attempts
        row = await db.read(
            lambda c: c.exec_driver_sql("""
            SELECT a.status,j.status,x.code FROM jobs j JOIN job_actions a ON j.id=a.job_id
            JOIN alerts x ON x.action_id=a.id
        """).one()
        )
        assert row == ("UNKNOWN", "UNKNOWN", "HUB_RESTART")
    finally:
        await db.close()
