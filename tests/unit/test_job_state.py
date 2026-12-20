from itertools import combinations_with_replacement

import pytest
from hypothesis import given
from hypothesis import strategies as st
from sqlalchemy.exc import IntegrityError

from app.core.clock import FakeClock
from app.core.job_state import Action, Job, JobState, aggregate
from app.db import Database


def expected(actions, started):
    active = [a for a in actions if a != "CANCELLED"]
    if not active:
        return "CANCELLED"
    if any(a in ("PENDING", "CLAIMED") for a in active):
        return "RUNNING" if started else "QUEUED"
    if all(a == "DONE" for a in active):
        return "DONE"
    if "DONE" in active:
        return "PARTIAL"
    return "UNKNOWN" if "UNKNOWN" in active else "FAILED"


@given(st.lists(st.sampled_from(list(Action))), st.booleans())
def test_aggregate(actions, started):
    assert aggregate(actions, started=started) == expected(actions, started)


def test_all_job_combinations():
    for n in range(3):
        for actions in combinations_with_replacement(Action, n):
            for started in (False, True):
                assert aggregate(actions, started=started) == expected(actions, started)


JOB_SQL = """INSERT INTO jobs(id,comment_id,stream_id,idempotency_key,status,run_at,
           cancel_window_sec,created_at,updated_at)
           VALUES (?,1,'s',?,'QUEUED',10,10,'1970-01-01T00:00:00Z','1970-01-01T00:00:00Z')"""
ACTION_SQL = """INSERT INTO job_actions(job_id,comment_id,stream_id,action_type,status,
              max_attempts,expires_at,payload_json) VALUES (?,1,'s',?,'PENDING',2,100,'{}')"""


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path)
    await database.open()

    def seed(c):
        c.exec_driver_sql("""INSERT INTO streams
            (id,post_url,post_id,status,started_at,active_session_id)
            VALUES ('s','synthetic','1','ACTIVE','1970-01-01T00:00:00Z','tab')""")
        c.exec_driver_sql("""INSERT INTO capture_sessions(id,stream_id,started_at)
            VALUES ('tab','s','1970-01-01T00:00:00Z')""")
        c.exec_driver_sql("""INSERT INTO comments(stream_id,session_id,seq,client_event_id,
            fingerprint,occurrence_index,author_name,author_key,text,capture_mode,captured_at)
            VALUES ('s','tab',1,'event','fp',1,'buyer','a','','live','1970-01-01T00:00:00Z')""")
        c.exec_driver_sql(JOB_SQL, ("j", "one"))
        c.exec_driver_sql(ACTION_SQL, ("j", "dm"))
        c.exec_driver_sql(ACTION_SQL, ("j", "print"))

    try:
        await database.write(seed)
        yield database
    finally:
        await database.close()


def status(c):
    return c.exec_driver_sql("SELECT status FROM jobs WHERE id='j'").scalar_one()


def claim(state):
    return state.claim(1, "worker", stream="s", session="tab")


@pytest.mark.parametrize(
    ("target", "job"),
    [(Action.CANCELLED, Job.CANCELLED), (Action.SKIPPED, Job.FAILED), (Action.EXPIRED, Job.FAILED)],
)
async def test_pending(db, target, job):
    def check(c):
        clock = FakeClock()
        state = JobState(c, clock)
        assert state.pending(2, Action.CANCELLED)
        assert status(c) == Job.QUEUED
        assert not state.pending(1, Action.EXPIRED)
        clock.advance(100)
        assert not state.start("j")
        assert state.pending(1, target)
        assert not state.pending(1, target)
        assert status(c) == job

    await db.write(check)


@pytest.mark.parametrize(
    ("target", "job"),
    [
        (Action.DONE, Job.DONE),
        (Action.UNKNOWN, Job.UNKNOWN),
        (Action.FAILED, Job.FAILED),
        (Action.SKIPPED, Job.FAILED),
    ],
)
async def test_claimed(db, target, job):
    def check(c):
        clock = FakeClock(9)
        state = JobState(c, clock)
        assert not state.start("j")
        clock.advance(1)
        assert not claim(state)
        assert state.start("j")
        assert not state.start("j")
        assert not state.claim(1, "worker", stream="s", session="other")
        token = claim(state)
        assert token and not claim(state)
        assert not state.pending(1, Action.CANCELLED)
        assert state.pending(2, Action.CANCELLED)
        assert status(c) == Job.RUNNING
        assert not state.finish(1, "stale", target)
        assert not state.finish(1, token, Action.DONE)
        if target in (Action.DONE, Action.UNKNOWN):
            assert state.checkpoint(1, token, stream="s", session="tab")
            assert not state.checkpoint(1, token, stream="s", session="tab")
            assert not state.requeue(1, token, release=True)
            assert not state.finish(1, token, Action.SKIPPED, code="DM_UNAVAILABLE")
        if target == Action.SKIPPED:
            assert not state.finish(1, token, target)
        code = "ALREADY_REPLIED" if target == Action.SKIPPED else None
        assert state.finish(1, token, target, code=code)
        assert not state.finish(1, token, target)
        assert status(c) == job
        count = c.exec_driver_sql("SELECT count(*) FROM alerts").scalar_one()
        assert count == int(target in (Action.FAILED, Action.UNKNOWN))

    await db.write(check)


async def test_retry_release_and_partial(db):
    def check(c):
        clock = FakeClock(10)
        state = JobState(c, clock)
        assert state.start("j")
        token = claim(state)
        assert state.requeue(1, token, release=True)
        assert state.requeue(1, claim(state), delay=5)
        assert not claim(state)
        clock.advance(5)
        current = claim(state)
        assert current and current != token
        assert not state.requeue(1, current)
        assert state.finish(1, current, Action.FAILED)
        assert status(c) == Job.RUNNING
        printer = state.claim(2, "local", stream="s")
        assert not state.requeue(2, printer, bytes_sent=1)
        assert state.requeue(2, printer, bytes_sent=0)
        assert state.finish(2, state.claim(2, "local", stream="s"), Action.DONE)
        assert status(c) == Job.PARTIAL

    await db.write(check)


async def test_pause_expiry(db):
    def check(c):
        clock = FakeClock(10)
        state = JobState(c, clock)
        pause = "INSERT INTO settings VALUES ('global_pause','true','1970-01-01T00:00:10Z')"
        c.exec_driver_sql(pause)
        assert not state.start("j")
        c.exec_driver_sql("DELETE FROM settings")
        assert state.start("j")
        token = claim(state)
        c.exec_driver_sql(pause)
        assert not state.checkpoint(1, token, stream="s", session="tab")
        assert not state.claim(2, "local", stream="s")
        assert state.requeue(1, token, release=True)
        c.exec_driver_sql("DELETE FROM settings")
        clock.advance(90)
        assert not claim(state)

    await db.write(check)


async def test_active_guard(db):
    def check(c):
        state = JobState(c, FakeClock(10))
        c.exec_driver_sql(JOB_SQL, ("other", "two"))
        with pytest.raises(IntegrityError, match="UNIQUE"):
            c.exec_driver_sql(ACTION_SQL, ("other", "print"))
        assert state.start("j")
        token = state.claim(2, "local", stream="s")
        with pytest.raises(IntegrityError, match="UNIQUE"):
            c.exec_driver_sql(ACTION_SQL, ("other", "print"))
        assert state.finish(2, token, Action.DONE)
        c.exec_driver_sql(ACTION_SQL, ("other", "print"))

    await db.write(check)


async def test_atomic_rollback(db):
    def abort(c):
        state = JobState(c, FakeClock(10))
        assert state.pending(2, Action.CANCELLED)
        assert state.start("j")
        assert state.finish(1, claim(state), Action.FAILED)
        assert status(c) == Job.FAILED
        assert c.exec_driver_sql("SELECT count(*) FROM alerts").scalar_one() == 1
        raise RuntimeError("abort transaction")

    with pytest.raises(RuntimeError, match="abort transaction"):
        await db.write(abort)

    def verify(c):
        assert status(c) == Job.QUEUED
        assert c.exec_driver_sql("SELECT count(*) FROM alerts").scalar_one() == 0
        assert (
            c.exec_driver_sql(
                "SELECT count(*) FROM job_actions WHERE status='PENDING' AND attempts=0"
            ).scalar_one()
            == 2
        )

    await db.read(verify)
