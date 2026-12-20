"""Connection-local outbox and bounded, loop-owned WebSocket subscriptions."""

import asyncio
import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import Connection

from .clock import Clock, utc_iso

type Event = tuple[str, dict[str, Any]]
type Subscription = asyncio.Queue[dict[str, Any] | None]


class EventBus:
    def __init__(self, clock: Clock, capacity: int = 512):
        self.clock = clock
        self.capacity = capacity
        self.listeners: set[Subscription] = set()

    @contextmanager
    def subscribe(self) -> Iterator[Subscription]:
        queue: Subscription = asyncio.Queue(self.capacity)
        self.listeners.add(queue)
        try:
            yield queue
        finally:
            self.listeners.discard(queue)

    def publish(self, events: list[Event]) -> None:
        now = self.clock.now()
        for kind, data in events:
            message = {"v": 1, "type": kind, "ts": utc_iso(now), "server_time": now, "data": data}
            for queue in tuple(self.listeners):
                if queue.full():
                    # Force a fresh snapshot on reconnect instead of silently dropping changes.
                    self.listeners.discard(queue)
                    while not queue.empty():
                        queue.get_nowait()
                    queue.put_nowait(None)
                else:
                    queue.put_nowait(message)


def install(conn: Connection) -> None:
    # TEMP triggers participate in rollback and nested savepoints. No persistent schema changes.
    conn.exec_driver_sql("CREATE TEMP TABLE outbox(kind TEXT,data TEXT)")
    conn.exec_driver_sql("CREATE TEMP TABLE ready(action_id INTEGER PRIMARY KEY,session_id TEXT)")
    conn.info["event_outbox"] = True
    conn.exec_driver_sql("""
        CREATE TEMP TRIGGER clear_ready AFTER UPDATE OF status ON main.job_actions
        WHEN NEW.status!='PENDING' BEGIN DELETE FROM ready WHERE action_id=NEW.id; END
    """)
    triggers = [
        (
            "comment.created",
            "INSERT",
            "comments",
            "",
            "'comment_id',NEW.id,'stream_id',NEW.stream_id",
        ),
        (
            "comment.updated",
            "UPDATE",
            "comments",
            "",
            "'comment_id',NEW.id,'stream_id',NEW.stream_id",
        ),
        ("job.queued", "INSERT", "jobs", "", "'job_id',NEW.id,'run_at',NEW.run_at"),
        (
            "job.updated",
            "UPDATE",
            "jobs",
            "WHEN OLD.status!=NEW.status OR OLD.run_at!=NEW.run_at",
            "'job_id',NEW.id,'status',NEW.status,'run_at',NEW.run_at",
        ),
        (
            "action.updated",
            "UPDATE",
            "job_actions",
            "WHEN OLD.status!=NEW.status OR OLD.checkpoint IS NOT NEW.checkpoint",
            "'action_id',NEW.id,'job_id',NEW.job_id,'status',NEW.status",
        ),
        ("alert.raised", "INSERT", "alerts", "", "'alert_id',NEW.id,'code',NEW.code"),
        (
            "alert.acked",
            "UPDATE",
            "alerts",
            "WHEN OLD.acknowledged=0 AND NEW.acknowledged=1",
            "'alert_id',NEW.id",
        ),
        (
            "stream.health",
            "UPDATE",
            "streams",
            "WHEN NEW.status!=OLD.status",
            "'stream_id',NEW.id,'status',NEW.status,'last_heartbeat_at',NEW.last_heartbeat_at",
        ),
    ]
    triggers.append(
        (
            "alert.raised",
            "UPDATE",
            "alerts",
            "WHEN NEW.count>OLD.count",
            "'alert_id',NEW.id,'code',NEW.code,'count',NEW.count",
        )
    )
    internal = "('global_pause','paused_at','dm_next_at','dm_failure_count')"
    for op in ("INSERT", "UPDATE"):
        changed = " AND OLD.value_json!=NEW.value_json" if op == "UPDATE" else ""
        triggers.extend(
            [
                (
                    "pause.changed",
                    op,
                    "settings",
                    "WHEN NEW.key='global_pause'" + changed,
                    "'global_pause',json(NEW.value_json)",
                ),
                (
                    "settings.changed",
                    op,
                    "settings",
                    f"WHEN NEW.key NOT IN {internal}" + changed,
                    "'key',NEW.key",
                ),
            ]
        )
    for index, (kind, op, table, condition, fields) in enumerate(triggers):
        conn.exec_driver_sql(f"""
            CREATE TEMP TRIGGER notify_{index} AFTER {op} ON main.{table} {condition}
            BEGIN
              INSERT INTO outbox VALUES ('{kind}',json_object({fields}));
            END
        """)


def drain(conn: Connection) -> list[Event]:
    rows = conn.exec_driver_sql("SELECT kind,data FROM outbox ORDER BY rowid").all()
    if rows:
        conn.exec_driver_sql("DELETE FROM outbox")
    return [(kind, json.loads(data)) for kind, data in rows]


def notify_ready(conn: Connection, now: float, eligible: Callable[[float], bool]) -> None:
    if not conn.info.get("event_outbox"):
        return
    # One wake-up per eligibility change, including retry backoff and pacing delays.
    candidate = conn.exec_driver_sql(
        """
        SELECT a.id,a.stream_id,s.active_session_id FROM job_actions a
        JOIN jobs j ON j.id=a.job_id JOIN streams s ON s.id=a.stream_id
        WHERE a.action_type='dm' AND a.status='PENDING' AND j.status='RUNNING'
        AND s.status='ACTIVE' AND s.active_session_id IS NOT NULL
        AND a.attempts<a.max_attempts AND a.checkpoint IS NULL
        AND j.run_at<=? AND a.next_attempt_at<=? AND a.expires_at>?
        AND NOT EXISTS (SELECT 1 FROM job_actions b WHERE b.action_type='dm'
            AND b.stream_id=a.stream_id AND b.status='CLAIMED')
        ORDER BY max(j.run_at,a.next_attempt_at),a.id LIMIT 1
    """,
        (now, now, now),
    ).one_or_none()
    if candidate is None or not eligible(now):
        conn.exec_driver_sql("DELETE FROM ready")
        return
    conn.exec_driver_sql(
        "DELETE FROM ready WHERE action_id!=? OR session_id!=?",
        (candidate.id, candidate.active_session_id),
    )
    inserted = conn.exec_driver_sql(
        "INSERT OR IGNORE INTO ready VALUES (?,?)", (candidate.id, candidate.active_session_id)
    )
    if inserted.rowcount:
        conn.exec_driver_sql(
            """INSERT INTO outbox VALUES ('dm.ready',
            json_object('action_id',?,'stream_id',?,'session_id',?))""",
            tuple(candidate),
        )


def preflight(conn: Connection, comment: int) -> str:
    from uuid import uuid4

    from .intent import QueueError

    request_id = str(uuid4())
    result = conn.exec_driver_sql(
        """
        INSERT INTO outbox SELECT 'preflight.request',
        json_object('request_id',?,'comment_id',c.id,'stream_id',s.id,
                    'session_id',s.active_session_id)
        FROM comments c JOIN streams s ON s.id=c.stream_id
        WHERE c.id=? AND s.status='ACTIVE' AND s.active_session_id IS NOT NULL
    """,
        (request_id, comment),
    )
    if not result.rowcount:
        raise QueueError("COMMENT_NOT_ACTIVE")
    return request_id
