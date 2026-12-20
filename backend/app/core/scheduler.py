"""Dispatch eligibility and lease recovery. No executor side effects."""

import asyncio

from sqlalchemy import Connection, text

from ..db import Database
from .admin import purge
from .clock import Clock
from .event_bus import notify_ready
from .health import observe
from .intent import settings
from .job_state import Action, JobState


class Scheduler:
    def __init__(self, conn: Connection, clock: Clock):
        self.conn = conn
        self.clock = clock
        self.state = JobState(conn, clock)

    def _reap(self, boot: bool) -> None:
        rows = self.conn.execute(
            text("""
            SELECT id,action_type,lease_token,attempts,max_attempts,checkpoint
            FROM job_actions WHERE status='CLAIMED' AND (:boot OR lease_expires_at<=:now)
        """),
            {"boot": boot, "now": self.clock.now()},
        ).all()
        for row in rows:
            token = row.lease_token
            if row.action_type == "print" or row.checkpoint is not None:
                self.state.finish(
                    row.id, token, Action.UNKNOWN, code="HUB_RESTART" if boot else "LEASE_LOST"
                )
            elif settings(self.conn).get("global_pause"):
                self.state.requeue(row.id, token, release=True)
            elif row.attempts >= row.max_attempts:
                self.state.finish(row.id, token, Action.FAILED, code="LEASE_LOST")
            else:
                self.state.requeue(row.id, token, delay=5 if row.attempts == 1 else 15)

    def recover(self) -> None:
        self._reap(True)
        cfg = settings(self.conn)
        now = cfg["paused_at"] if cfg.get("global_pause") else self.clock.now()
        rows = self.conn.execute(
            text("""
            SELECT a.id,a.expires_at,j.cancel_window_sec,j.status
            FROM job_actions a JOIN jobs j ON j.id=a.job_id WHERE a.status='PENDING'
        """)
        ).all()
        for r in rows:
            # The original deadline includes the cancel window and any paused time.
            # A queued job must have enough remaining time for a complete new window.
            window = r.cancel_window_sec if r.status == "QUEUED" else 0
            if r.expires_at <= now + window:
                self.state.pending(r.id, Action.CANCELLED, "EXPIRED_WHILE_DOWN")
        if not cfg.get("global_pause"):
            self.state.fresh_windows()

    def tick(self) -> None:
        observe(self.conn, self.clock.now())
        self._reap(False)
        if settings(self.conn).get("global_pause"):
            if self.conn.info.get("event_outbox"):
                self.conn.exec_driver_sql("DELETE FROM ready")
            return
        now = self.clock.now()
        expired = (
            self.conn.execute(
                text("""
            SELECT id FROM job_actions WHERE status='PENDING' AND expires_at<=:now
        """),
                {"now": now},
            )
            .scalars()
            .all()
        )
        for action in expired:
            self.state.pending(action, Action.EXPIRED)
        due = (
            self.conn.execute(
                text("""
            SELECT id FROM jobs WHERE status='QUEUED' AND run_at<=:now ORDER BY run_at,id
        """),
                {"now": now},
            )
            .scalars()
            .all()
        )
        for job in due:
            self.state.start(job)
        notify_ready(self.conn, now, self.state.dm_ready)

    def claim_next(
        self, kind: str, worker: str, stream: str, session: str | None = None
    ) -> tuple[int, str] | None:
        rows = (
            self.conn.execute(
                text("""
            SELECT a.id FROM job_actions a JOIN jobs j ON j.id=a.job_id
            WHERE a.stream_id=:stream AND a.action_type=:kind AND a.status='PENDING'
              AND j.status='RUNNING' AND j.run_at<=:now AND a.next_attempt_at<=:now
              AND a.expires_at>:now ORDER BY max(j.run_at,a.next_attempt_at),a.id
        """),
                {"stream": stream, "kind": kind, "now": self.clock.now()},
            )
            .scalars()
            .all()
        )
        for action in rows:
            token = self.state.claim(action, worker, stream=stream, session=session)
            if token:
                return action, token
        return None


async def run(db: Database, clock: Clock) -> None:
    next_purge = clock.now()
    while True:
        await asyncio.sleep(0.2)
        if clock.now() >= next_purge:
            await db.write(lambda conn: purge(conn, clock.now()))
            next_purge = clock.now() + 86400
        await db.write(lambda conn: Scheduler(conn, clock).tick())
