"""Synchronous stream operations, called in the database writer transaction."""

from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, text

from ..schemas import Attach, Capture, CommentUpdate, Heartbeat, SnapshotRequest
from .clock import Clock, utc_iso
from .health import observe
from .identity import Identity, IdentityError
from .job_state import JobState


class CaptureError(Exception):
    def __init__(self, code: str, status: int = 409):
        self.code = code
        self.status = status
        super().__init__(code)


class Streams:
    def __init__(self, conn: Connection, clock: Clock):
        self.conn = conn
        self.clock = clock
        self.identity = Identity(conn, clock)

    def attach(self, request: Attach) -> dict[str, object]:
        active = self.conn.execute(
            text("""
            SELECT s.id,s.post_url,s.active_session_id,c.tab_id FROM streams s
            LEFT JOIN capture_sessions c ON c.id=s.active_session_id
            WHERE s.status='ACTIVE'
        """)
        ).one_or_none()
        now = utc_iso(self.clock.now())
        if active:
            reload_tab = (
                active.post_url == request.post_url
                and active.tab_id == request.tab_id
                and active.active_session_id == str(request.previous_session_id)
            )
            if not reload_tab and not request.takeover:
                raise CaptureError("STREAM_ACTIVE_ELSEWHERE")
            self._close(active.id, active.active_session_id, "reload" if reload_tab else "takeover")

        stream = self.conn.execute(
            text("SELECT id FROM streams WHERE post_url=:url"), {"url": request.post_url}
        ).scalar_one_or_none()
        session = str(uuid4())
        args = {
            "id": stream or str(uuid4()),
            "url": request.post_url,
            "post": request.post_id,
            "session": session,
            "now": now,
            "tab": request.tab_id,
            "version": request.extension_version,
            "profile": request.selector_profile,
        }
        if stream is None:
            self.conn.execute(
                text("""
                INSERT INTO streams(id,post_url,post_id,status,active_session_id,started_at)
                VALUES (:id,:url,:post,'ACTIVE',:session,:now)
            """),
                args,
            )
        else:
            self.conn.execute(
                text("""
                UPDATE streams SET status='ACTIVE',active_session_id=:session,
                    last_heartbeat_at=NULL,ended_at=NULL WHERE id=:id
            """),
                args,
            )
        self.conn.execute(
            text("""
            INSERT INTO capture_sessions
              (id,stream_id,tab_id,extension_version,selector_profile,started_at)
            VALUES (:session,:id,:tab,:version,:profile,:now)
        """),
            args,
        )
        self.conn.exec_driver_sql("DELETE FROM visible_comments")
        return {"schema_version": 1, "stream_id": args["id"], "session_id": session}

    def _close(self, stream: str, session: str, reason: str) -> None:
        args = {
            "stream": stream,
            "session": session,
            "reason": reason,
            "now": utc_iso(self.clock.now()),
        }
        self.conn.execute(
            text("""
            UPDATE capture_sessions SET ended_at=:now,end_reason=:reason
            WHERE stream_id=:stream AND id=:session AND ended_at IS NULL
        """),
            args,
        )
        self.conn.execute(
            text("""
            UPDATE streams SET status='ENDED',ended_at=:now,active_session_id=NULL
            WHERE id=:stream AND active_session_id=:session
        """),
            args,
        )

    def verify(self, stream: UUID, session: UUID, post: str | None = None) -> None:
        row = self.conn.execute(
            text("""
            SELECT post_id,active_session_id,status FROM streams WHERE id=:id
        """),
            {"id": str(stream)},
        ).one_or_none()
        if not row or (post is not None and post != row.post_id):
            raise CaptureError("STREAM_MISMATCH")
        if row.status != "ACTIVE" or row.active_session_id != str(session):
            raise CaptureError("SESSION_INACTIVE")

    def heartbeat(self, stream: UUID, body: Heartbeat) -> dict[str, object]:
        self.verify(stream, body.session_id)
        self.conn.execute(
            text("UPDATE streams SET last_heartbeat_at=:now WHERE id=:id"),
            {"id": str(stream), "now": self.clock.now()},
        )
        return {"schema_version": 1, "state": observe(self.conn, self.clock.now(), body)}

    def end(self, stream: UUID, session: UUID) -> dict[str, int]:
        self.verify(stream, session)
        self._close(str(stream), str(session), "ended")
        return {"schema_version": 1}

    def _comment(self, stream: UUID, comment: int) -> dict[str, Any]:
        row = (
            self.conn.execute(
                text("SELECT * FROM comments WHERE id=:id AND stream_id=:stream"),
                {"id": comment, "stream": str(stream)},
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise CaptureError("COMMENT_NOT_FOUND", 404)
        return dict(row)

    def ingest(self, event: Capture) -> tuple[int, dict[str, Any]]:
        self.verify(event.stream_id, event.session_id, event.post_id)
        if event.capture_mode != "live":
            raise CaptureError("SNAPSHOT_REQUIRED", 422)
        try:
            match = self.identity.ingest(event)
        except IdentityError as exc:
            raise CaptureError(str(exc)) from exc
        self.conn.exec_driver_sql(
            "INSERT OR IGNORE INTO visible_comments VALUES (?)", (match.comment_id,)
        )
        return (201 if match.created else 200, self._comment(event.stream_id, match.comment_id))

    def batch(self, events: list[Capture]) -> dict[str, object]:
        results = []
        for event in events:
            try:
                with self.conn.begin_nested():
                    status, row = self.ingest(event)
                    results.append({"schema_version": 1, "status": status, "comment": row})
            except CaptureError as exc:
                results.append(
                    {
                        "schema_version": 1,
                        "status": exc.status,
                        "error": {"code": exc.code, "message": "Capture rejected", "detail": {}},
                    }
                )
        return {"schema_version": 1, "results": results}

    def snapshot(self, stream: UUID, body: SnapshotRequest) -> dict[str, int]:
        self.verify(stream, body.session_id, body.post_id)
        if any(
            e.stream_id != stream or e.session_id != body.session_id or e.post_id != body.post_id
            for e in body.events
        ):
            raise CaptureError("STREAM_MISMATCH")
        result = self.identity.snapshot(body.events)
        self.conn.exec_driver_sql("DELETE FROM visible_comments")
        if result.matches:
            self.conn.exec_driver_sql(
                "INSERT OR IGNORE INTO visible_comments VALUES (?)",
                [(m.comment_id,) for m in result.matches],
            )
        return {"schema_version": 1, "inserted": result.inserted, "known": result.known}

    def update(self, event: CommentUpdate) -> dict[str, Any]:
        self.verify(event.stream_id, event.session_id, event.post_id)
        self._comment(event.stream_id, event.comment_id)
        if event.external_comment_id:
            self.identity.adopt(str(event.stream_id), event.comment_id, event.external_comment_id)
        self.conn.execute(
            text("""
            UPDATE comments SET edited_text=coalesce(:edited,edited_text),
                deleted_at=coalesce(deleted_at,:deleted),dm_state=coalesce(:dm,dm_state)
            WHERE id=:id AND stream_id=:stream
        """),
            {
                "edited": event.edited_text,
                "deleted": utc_iso(self.clock.now()) if event.deleted else None,
                "dm": event.dm_state,
                "id": event.comment_id,
                "stream": str(event.stream_id),
            },
        )
        if event.dm_state == "replied":
            JobState(self.conn, self.clock).observed_reply(event.comment_id)
        return self._comment(event.stream_id, event.comment_id)
