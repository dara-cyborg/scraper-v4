"""DM protocol. All operations run under Database.write."""

import json
from typing import Any

from sqlalchemy import text

from ..schemas import Ack, Checkpoint, DMClaim
from .intent import QueueError, settings
from .job_state import Action, JobState
from .scheduler import Scheduler

RETRY = {
    "DIALOG_TIMEOUT",
    "COMPOSER_TIMEOUT",
    "COMPOSER_MISMATCH",
    "NODE_NOT_READY",
    "TAB_BUSY",
    "REHYDRATE_TIMEOUT",
}
SKIP = {"DM_UNAVAILABLE", "ALREADY_REPLIED"}


def claim(state: JobState, body: DMClaim) -> dict[str, Any] | None:
    scheduler = Scheduler(state.conn, state.clock)
    result = scheduler.claim_next("dm", body.worker_id, str(body.stream_id), str(body.session_id))
    if result is None:
        return None
    action, token = result
    row = state.conn.execute(
        text("""
        SELECT a.comment_id,a.payload_json,a.lease_expires_at,c.external_comment_id,c.author_name,
            coalesce(c.edited_text,c.text) AS body
        FROM job_actions a JOIN comments c ON a.comment_id=c.id WHERE a.id=:id
    """),
        {"id": action},
    ).one()
    return {
        "schema_version": 1,
        "action_id": action,
        "comment_id": row.comment_id,
        "lease_token": token,
        "lease_expires_at": row.lease_expires_at,
        "external_comment_id": row.external_comment_id,
        "author_name": row.author_name,
        "comment_text": row.body,
        "rendered_text": json.loads(row.payload_json)["rendered_text"],
    }


def checkpoint(state: JobState, action: int, body: Checkpoint) -> None:
    if settings(state.conn).get("global_pause"):
        raise QueueError("PAUSED")
    if not state.checkpoint(
        action, str(body.lease_token), stream=str(body.stream_id), session=str(body.session_id)
    ):
        raise QueueError("LEASE_LOST")


def release(state: JobState, action: int, token: str) -> None:
    valid = state.conn.execute(
        text("""
        SELECT 1 FROM job_actions WHERE id=:id AND action_type='dm' AND lease_expires_at>:now
    """),
        {"id": action, "now": state.clock.now()},
    ).first()
    if not valid or not state.requeue(action, token, release=True):
        raise QueueError("LEASE_LOST")


def acknowledge(state: JobState, action: int, body: Ack) -> dict[str, Any]:
    token = str(body.lease_token)
    row = state.conn.execute(
        text("""
        SELECT status,checkpoint,lease_expires_at,attempts,max_attempts FROM job_actions
        WHERE id=:id AND action_type='dm' AND lease_token=:token AND status IN ('CLAIMED','UNKNOWN')
    """),
        {"id": action, "token": token},
    ).one_or_none()
    if not row:
        raise QueueError("LEASE_LOST")
    late = row.status == "UNKNOWN"
    if not late and row.lease_expires_at <= state.clock.now():
        if not row.checkpoint:
            raise QueueError("LEASE_LOST")
        state.finish(action, token, Action.UNKNOWN, code="LEASE_LOST")
        late = True
    code: str | None = body.error_code
    if body.outcome != "failed_known":
        if not row.checkpoint:
            raise QueueError("CHECKPOINT_REQUIRED")
        evidence = body.evidence
        confirmed = (
            body.outcome == "sent_confirmed"
            and evidence is not None
            and evidence.dialog_closed
            and evidence.see_response
        )
        target = Action.DONE if confirmed else Action.UNKNOWN
        code = None if confirmed else "SENT_UNCONFIRMED"
    elif row.checkpoint:
        # Only a definite platform failure may settle an attempted send as failed.
        target = Action.FAILED if code in ("SEND_FAILED", "BLOCKED_BY_PLATFORM") else Action.UNKNOWN
    elif code in SKIP:
        target = Action.SKIPPED
    elif code in RETRY and row.attempts < row.max_attempts:
        target = Action.PENDING
    else:
        target = Action.FAILED
        code = code or "FAILED_KNOWN"
    if late:
        if target not in (Action.DONE, Action.FAILED):
            raise QueueError("LEASE_LOST")
        state.reconcile(action, "late_ack", sent=target == Action.DONE, token=token, code=code)
        if code == "BLOCKED_BY_PLATFORM":
            state.pause()
    elif target == Action.PENDING:
        if not state.requeue(action, token, delay=5 if row.attempts == 1 else 15):
            raise QueueError("LEASE_LOST")
    elif not state.finish(action, token, target, code=code):
        raise QueueError("LEASE_LOST")
    return {"schema_version": 1, "status": target, "reconciled": late}
