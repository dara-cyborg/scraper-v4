"""Transaction-local state operations. Call inside Database.write only."""

import json
import random
from collections.abc import Iterable
from enum import StrEnum
from typing import Any
from uuid import uuid4

from sqlalchemy import Connection, text

from ..schemas import Trigger
from .clock import Clock, utc_iso
from .health import alert
from .intent import QueueError, payloads, settings


class Action(StrEnum):
    PENDING = "PENDING"
    CLAIMED = "CLAIMED"
    DONE = "DONE"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"
    SKIPPED = "SKIPPED"


class Job(StrEnum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    DONE = "DONE"
    PARTIAL = "PARTIAL"
    UNKNOWN = "UNKNOWN"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


def aggregate(actions: Iterable[Action], *, started: bool) -> Job:
    remaining = set(actions) - {Action.CANCELLED}
    if not remaining:
        return Job.CANCELLED
    if remaining & {Action.PENDING, Action.CLAIMED}:
        return Job.RUNNING if started else Job.QUEUED
    if Action.DONE in remaining:
        return Job.DONE if len(remaining) == 1 else Job.PARTIAL
    return Job.UNKNOWN if Action.UNKNOWN in remaining else Job.FAILED


_UNPAUSED = """NOT EXISTS (
    SELECT 1 FROM settings WHERE key='global_pause' AND value_json='true'
)"""
_SESSION = """EXISTS (
    SELECT 1 FROM streams s WHERE s.id=job_actions.stream_id AND s.id=:stream
    AND s.status='ACTIVE' AND s.active_session_id=:session
)"""


class JobState:
    def __init__(self, conn: Connection, clock: Clock):
        if not conn.in_transaction():
            raise RuntimeError("State changes require a writer transaction")
        self.conn = conn
        self.clock = clock

    def _change(
        self, sql: str, now: float, *, reconciliation: bool = False, **params: object
    ) -> bool:
        row = self.conn.execute(
            text(sql + " RETURNING job_id,id,status,action_type,error_code"), {**params, "now": now}
        ).one_or_none()
        if row is None:
            return False
        job_id, action_id, status, kind, code = row
        if reconciliation:
            self.conn.execute(
                text("""
                UPDATE alerts SET acknowledged=1 WHERE action_id=:id AND acknowledged=0
            """),
                {"id": action_id},
            )
        elif kind == "dm" and status in (
            Action.FAILED,
            Action.UNKNOWN,
            Action.DONE,
            Action.SKIPPED,
        ):
            self._dm_finished(Action(status), code)
        stamp = utc_iso(now)
        if (
            status in (Action.FAILED, Action.UNKNOWN, Action.EXPIRED)
            or code == "EXPIRED_WHILE_DOWN"
        ):
            scope = self.conn.exec_driver_sql(
                "SELECT stream_id,comment_id FROM job_actions WHERE id=?", (action_id,)
            ).one()
            alert(
                self.conn,
                stamp,
                scope.stream_id,
                code or status,
                "Action requires review",
                action=action_id,
                comment=scope.comment_id,
                severity="error",
            )
            if code in ("SELECTOR_MISMATCH", "AMBIGUOUS_BUTTON", "DIALOG_MISMATCH"):
                alert(
                    self.conn,
                    stamp,
                    scope.stream_id,
                    "SELECTOR_HEALTH",
                    "Verify the selector profile",
                    severity="error",
                )
        rows = self.conn.execute(
            text("""
            SELECT j.status, a.status FROM jobs j JOIN job_actions a ON a.job_id=j.id
            WHERE j.id=:job
        """),
            {"job": job_id},
        ).all()
        old = Job(rows[0][0])
        updated = aggregate((Action(r[1]) for r in rows), started=old != Job.QUEUED)
        result = self.conn.execute(
            text("""
            UPDATE jobs SET status=:new, updated_at=:stamp WHERE id=:job AND status=:old
        """),
            {"job": job_id, "new": updated, "stamp": stamp, "old": old},
        )
        if result.rowcount != 1:
            raise RuntimeError("Job changed during aggregation")
        return True

    def start(self, job_id: str) -> bool:
        now = self.clock.now()
        result = self.conn.execute(
            text(f"""
            UPDATE jobs SET status='RUNNING', updated_at=:stamp
            WHERE id=:job AND status='QUEUED' AND run_at<=:now AND {_UNPAUSED}
            AND EXISTS (SELECT 1 FROM job_actions WHERE job_id=:job
                        AND status='PENDING' AND expires_at>:now)
        """),
            {"job": job_id, "stamp": utc_iso(now), "now": now},
        )
        return result.rowcount == 1

    def pending(self, action_id: int, target: Action, code: str | None = None) -> bool:
        if target not in (Action.CANCELLED, Action.EXPIRED, Action.SKIPPED):
            raise ValueError("Invalid pending outcome")
        return self._change(
            f"""
            UPDATE job_actions SET status=:target, finished_at=:now,error_code=:code
            WHERE id=:id AND status='PENDING'
            AND (:target!='EXPIRED' OR (expires_at<=:now AND {_UNPAUSED}))
        """,
            self.clock.now(),
            id=action_id,
            target=target,
            code=code,
        )

    def claim(
        self, action_id: int, worker: str, *, stream: str, session: str | None = None
    ) -> str | None:
        kind = self.conn.execute(
            text("SELECT action_type FROM job_actions WHERE id=:id"), {"id": action_id}
        ).scalar_one_or_none()
        if kind == "dm" and not self.dm_ready(self.clock.now()):
            return None
        token = str(uuid4())
        ok = self._change(
            f"""
            UPDATE job_actions SET status='CLAIMED', attempts=attempts+1, started_at=:now,
                lease_token=:token, lease_expires_at=:now+45, worker_id=:worker,error_code=NULL,
                payload_json=CASE WHEN action_type='dm'
                    THEN json_set(payload_json,'$.claim_session',:session) ELSE payload_json END
            WHERE id=:id AND stream_id=:stream AND status='PENDING' AND checkpoint IS NULL
            AND attempts<max_attempts AND next_attempt_at<=:now AND expires_at>:now
            AND EXISTS (SELECT 1 FROM jobs j WHERE j.id=job_actions.job_id
                        AND j.stream_id=:stream AND j.status='RUNNING' AND j.run_at<=:now)
            AND ((action_type='print' AND NOT EXISTS (
                SELECT 1 FROM job_actions p WHERE p.status='CLAIMED' AND p.action_type='print'
                AND json_extract(p.payload_json,'$.printer_id')
                    IS json_extract(job_actions.payload_json,'$.printer_id')
            )) OR (action_type='dm' AND {_SESSION}
                AND NOT EXISTS (SELECT 1 FROM job_actions other WHERE other.stream_id=:stream
                                AND other.action_type='dm' AND other.status='CLAIMED')))
            AND {_UNPAUSED}
        """,
            self.clock.now(),
            id=action_id,
            worker=worker,
            token=token,
            stream=stream,
            session=session,
        )
        return token if ok else None

    def checkpoint(self, action_id: int, token: str, *, stream: str, session: str) -> bool:
        return self._change(
            f"""
            UPDATE job_actions SET checkpoint='about_to_send'
            WHERE id=:id AND action_type='dm' AND status='CLAIMED' AND lease_token=:token
            AND checkpoint IS NULL AND lease_expires_at>:now AND expires_at>:now
            AND json_extract(payload_json,'$.claim_session')=:session
            AND NOT EXISTS (SELECT 1 FROM comments c WHERE c.id=job_actions.comment_id
                            AND c.dm_state='replied')
            AND {_SESSION} AND {_UNPAUSED}
        """,
            self.clock.now(),
            id=action_id,
            token=token,
            stream=stream,
            session=session,
        )

    def requeue(
        self,
        action_id: int,
        token: str,
        *,
        release: bool = False,
        delay: float = 0,
        bytes_sent: int | None = None,
    ) -> bool:
        return self._change(
            """
            UPDATE job_actions SET status='PENDING', attempts=attempts-:refund,
                lease_token=NULL,lease_expires_at=NULL,worker_id=NULL,started_at=NULL,
                next_attempt_at=:now+:delay
            WHERE id=:id AND status='CLAIMED' AND lease_token=:token AND checkpoint IS NULL
            AND (:refund=1 OR attempts<max_attempts)
            AND (action_type='dm' OR :bytes_sent=0)
        """,
            self.clock.now(),
            id=action_id,
            token=token,
            refund=int(release),
            delay=max(0, delay),
            bytes_sent=bytes_sent,
        )

    def finish(
        self,
        action_id: int,
        token: str,
        target: Action,
        *,
        code: str | None = None,
        bytes_sent: int | None = None,
    ) -> bool:
        if target not in (Action.DONE, Action.FAILED, Action.UNKNOWN, Action.SKIPPED):
            raise ValueError("Invalid claimed outcome")
        return self._change(
            """
            UPDATE job_actions SET status=:target, finished_at=:now,error_code=:code,
                error_detail=CASE WHEN action_type='print' AND :target!='DONE'
                    THEN json_object('bytes_sent',:bytes_sent) ELSE NULL END
            WHERE id=:id AND status='CLAIMED' AND lease_token=:token
            AND (:target!='DONE' OR action_type='print' OR checkpoint='about_to_send')
            AND (:target!='SKIPPED' OR (action_type='dm' AND checkpoint IS NULL
                AND :code IN ('ALREADY_REPLIED','DM_UNAVAILABLE')))
            AND (action_type!='print' OR :target!='FAILED' OR :bytes_sent=0)
        """,
            self.clock.now(),
            id=action_id,
            token=token,
            target=target,
            code=code,
            bytes_sent=bytes_sent,
        )

    def report_print(
        self, action_id: int, token: str, *, ok: bool, code: str | None, bytes_sent: int | None
    ) -> bool:
        """Only confirmed zero-byte failures are safe for a second attempt."""
        row = self.conn.execute(
            text("""
            SELECT lease_expires_at,attempts,max_attempts FROM job_actions
            WHERE id=:id AND action_type='print' AND status='CLAIMED' AND lease_token=:token
        """),
            {"id": action_id, "token": token},
        ).one_or_none()
        if row is None:
            return False
        if row.lease_expires_at <= self.clock.now():
            return self.finish(
                action_id, token, Action.UNKNOWN, code="LEASE_LOST", bytes_sent=bytes_sent
            )
        if ok:
            return self.finish(action_id, token, Action.DONE, bytes_sent=bytes_sent)
        if bytes_sent == 0 and row.attempts < row.max_attempts:
            return self.requeue(action_id, token, delay=5, bytes_sent=0)
        target = Action.FAILED if bytes_sent == 0 else Action.UNKNOWN
        return self.finish(
            action_id, token, target, code=code or "ADAPTER_ERROR", bytes_sent=bytes_sent
        )

    def _put(self, key: str, value: object) -> None:
        self.conn.execute(
            text("""
            INSERT INTO settings(key,value_json,updated_at) VALUES (:key,:value,:stamp)
            ON CONFLICT(key) DO UPDATE SET
              value_json=excluded.value_json, updated_at=excluded.updated_at
        """),
            {"key": key, "value": json.dumps(value), "stamp": utc_iso(self.clock.now())},
        )

    def pause(self) -> None:
        if not settings(self.conn).get("global_pause"):
            self._put("paused_at", self.clock.now())
            self._put("global_pause", True)

    def resume(self) -> None:
        cfg = settings(self.conn)
        if not cfg.get("global_pause"):
            return
        now = self.clock.now()
        paused = float(cfg["paused_at"])
        self._put("global_pause", False)
        self._put("paused_at", None)
        self._put("dm_failure_count", 0)
        self.conn.execute(
            text("""
            UPDATE job_actions SET expires_at=expires_at+:elapsed
            WHERE status='PENDING' AND expires_at>:paused
        """),
            {"elapsed": max(0, now - paused), "paused": paused},
        )
        self.fresh_windows()

    def fresh_windows(self) -> None:
        now = self.clock.now()
        self.conn.execute(
            text("""
            UPDATE jobs SET run_at=:now+cancel_window_sec,updated_at=:stamp
            WHERE status IN ('QUEUED','RUNNING') AND EXISTS
            (SELECT 1 FROM job_actions WHERE job_id=jobs.id AND status='PENDING')
        """),
            {"now": now, "stamp": utc_iso(now)},
        )

    def trigger(self, comment: int, request: Trigger, *, fake_dm: bool = False) -> dict[str, Any]:
        kinds = {
            kind
            for kind, selected in (("print", request.do_print), ("dm", request.do_dm))
            if selected
        }
        if not kinds:
            raise QueueError("NO_ACTIONS", 422)
        key = request.idempotency_key
        existing = self.conn.execute(
            text("""
            SELECT id,comment_id FROM jobs WHERE idempotency_key=:key
        """),
            {"key": key},
        ).one_or_none()
        if existing:
            original = set(
                self.conn.execute(
                    text("""
                SELECT action_type FROM job_actions WHERE job_id=:job
            """),
                    {"job": existing.id},
                ).scalars()
            )
            if existing.comment_id != comment or original != kinds:
                raise QueueError("IDEMPOTENCY_CONFLICT")
            return self.preview(existing.id)
        cfg = settings(self.conn)
        if cfg.get("global_pause"):
            raise QueueError("PAUSED")
        snapshots = payloads(self.conn, comment, kinds, cfg, fake_dm)
        job = str(uuid4())
        now = self.clock.now()
        window = float(cfg.get("cancel_window_sec", 5))
        run = now + window
        with self.conn.begin_nested():
            self.conn.execute(
                text("""
                INSERT INTO jobs(id,comment_id,stream_id,idempotency_key,status,run_at,
                                 cancel_window_sec,created_at,updated_at)
                SELECT :job,id,stream_id,:key,'QUEUED',:run,:window,:stamp,:stamp
                FROM comments WHERE id=:comment
            """),
                {
                    "job": job,
                    "comment": comment,
                    "key": key,
                    "run": run,
                    "window": window,
                    "stamp": utc_iso(now),
                },
            )
            for kind, data in snapshots.items():
                ttl = cfg.get("action_expiry_sec." + kind, 90 if kind == "dm" else 300)
                result = self.conn.execute(
                    text("""
                    INSERT INTO job_actions(job_id,comment_id,stream_id,action_type,status,
                        max_attempts,expires_at,payload_json)
                    SELECT id,comment_id,stream_id,:kind,'PENDING',:attempts,:expiry,:payload
                    FROM jobs WHERE id=:job
                    ON CONFLICT(comment_id,action_type) WHERE status IN ('PENDING','CLAIMED')
                    DO NOTHING
                """),
                    {
                        "job": job,
                        "kind": kind,
                        "attempts": 3 if kind == "dm" else 2,
                        "expiry": run + ttl,
                        "payload": json.dumps(data),
                    },
                )
                if not result.rowcount:
                    raise QueueError("ACTIVE_ACTION_EXISTS")
        return self.preview(job)

    def preview(self, job: str) -> dict[str, Any]:
        rows = self.conn.execute(
            text("""
            SELECT j.run_at,a.id,a.action_type,a.status,a.expires_at,a.payload_json
            FROM jobs j JOIN job_actions a ON a.job_id=j.id WHERE j.id=:job ORDER BY a.id
        """),
            {"job": job},
        ).all()
        return {
            "schema_version": 1,
            "job_id": job,
            "run_at": rows[0].run_at,
            "server_time": self.clock.now(),
            "actions": [
                {
                    "id": r.id,
                    "action_type": r.action_type,
                    "status": r.status,
                    "expires_at": r.expires_at,
                }
                for r in rows
            ],
            "dm_preview": next(
                (
                    json.loads(r.payload_json)["rendered_text"]
                    for r in rows
                    if r.action_type == "dm"
                ),
                None,
            ),
        }

    def cancel(self, *, job: str | None = None, action: int | None = None) -> dict[str, Any]:
        ids = (
            self.conn.execute(
                text("""
            SELECT id FROM job_actions WHERE job_id=:job OR id=:action ORDER BY id
        """),
                {"job": job, "action": action},
            )
            .scalars()
            .all()
        )
        if not ids:
            raise QueueError("NOT_FOUND", 404)
        cancelled = []
        remaining = []
        for i in ids:
            if self.pending(i, Action.CANCELLED):
                cancelled.append(i)
            else:
                remaining.append(i)
        return {"schema_version": 1, "cancelled": cancelled, "not_cancelled": remaining}

    def dm_ready(self, now: float) -> bool:
        cfg = settings(self.conn)
        if cfg.get("global_pause"):
            return False
        if cfg.get("dm_failure_count", 0) >= cfg.get("auto_pause_after_failures", 3):
            self.pause()
            return False
        if now < cfg.get("dm_next_at", 0):
            return False
        sent = self.conn.execute(
            text("""
            SELECT count(*) FROM job_actions WHERE action_type='dm'
              AND checkpoint IS NOT NULL AND
              date(finished_at,'unixepoch','localtime')=date(:now,'unixepoch','localtime')
        """),
            {"now": now},
        ).scalar_one()
        return bool(sent < cfg.get("dm_daily_cap", 200))

    def _dm_finished(self, target: Action, code: str | None) -> None:
        cfg = settings(self.conn)
        self._put(
            "dm_next_at",
            self.clock.now()
            + cfg.get("dm_min_gap_sec", 8)
            + random.uniform(0, cfg.get("dm_gap_jitter_sec", 4)),
        )
        failures = (
            cfg.get("dm_failure_count", 0) + 1 if target in (Action.UNKNOWN, Action.FAILED) else 0
        )
        self._put("dm_failure_count", failures)
        if failures >= cfg.get("auto_pause_after_failures", 3) or code == "BLOCKED_BY_PLATFORM":
            self.pause()

    def renew(self, action: int, token: str) -> float:
        now = self.clock.now()
        result = self.conn.execute(
            text("""
            UPDATE job_actions SET lease_expires_at=min(started_at+120,:now+45)
            WHERE id=:id AND action_type='dm' AND status='CLAIMED' AND lease_token=:token
              AND lease_expires_at>:now AND started_at+120>:now
              AND (checkpoint IS NOT NULL OR expires_at>:now)
            RETURNING lease_expires_at
        """),
            {"id": action, "token": token, "now": now},
        ).scalar_one_or_none()
        if result is None:
            raise QueueError("LEASE_LOST")
        return float(result)

    def reconcile(
        self,
        action: int,
        source: str,
        *,
        sent: bool,
        token: str | None = None,
        code: str | None = None,
    ) -> None:
        if source not in ("operator", "late_ack", "evidence:see_response"):
            raise ValueError("Unsupported reconciliation source")
        if source == "evidence:see_response" and not sent:
            raise ValueError("Reply evidence only confirms a send")
        now = self.clock.now()
        target = Action.DONE if sent else Action.FAILED
        changed = self._change(
            """
            UPDATE job_actions SET status=:target,resolved_by=:source,error_code=:code
            WHERE id=:id AND action_type='dm' AND status='UNKNOWN'
            AND (:source!='late_ack' OR (lease_token=:token AND checkpoint='about_to_send'))
        """,
            now,
            id=action,
            source=source,
            reconciliation=True,
            target=target,
            token=token,
            code=code,
        )
        if not changed:
            raise QueueError("LEASE_LOST" if source == "late_ack" else "NOT_UNKNOWN")
        self.conn.execute(
            text("""
            INSERT INTO audit_log(at,actor,event,ref,detail_json)
            VALUES (:at,:source,'dm.reconciled',:ref,:detail)
        """),
            {
                "at": utc_iso(now),
                "source": source,
                "ref": str(action),
                "detail": json.dumps({"status": target}),
            },
        )

    def observed_reply(self, comment: int) -> None:
        ids = (
            self.conn.execute(
                text("""
            SELECT id FROM job_actions WHERE comment_id=:comment AND action_type='dm'
            AND status='UNKNOWN'
        """),
                {"comment": comment},
            )
            .scalars()
            .all()
        )
        for action in ids:
            self.reconcile(action, "evidence:see_response", sent=True)
