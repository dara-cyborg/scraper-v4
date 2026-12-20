"""Authenticated dashboard read models. No lease tokens or raw executor payloads."""

import base64
from typing import Any

from sqlalchemy import Connection, text

from .intent import QueueError, settings


def comment_page(
    conn: Connection,
    *,
    stream: str | None = None,
    q: str = "",
    cursor: str | None = None,
    limit: int = 50,
    comment: int | None = None,
) -> dict[str, Any]:
    before = None
    if cursor is not None:
        try:
            before = int(base64.b64decode(cursor, validate=True))
            if not 0 < before < 2**63:
                raise ValueError
        except ValueError as exc:
            raise QueueError("INVALID_CURSOR", 422) from exc
    query = q.strip()
    search = ""
    if query:
        search = """AND (c.id IN (SELECT rowid FROM comments_fts WHERE comments_fts MATCH :phrase)
            OR instr(lower(c.edited_text),lower(:query))>0)"""
    rows = (
        conn.execute(
            text(f"""
        SELECT c.id,c.seq,c.stream_id,c.author_name,c.text,c.edited_text,c.deleted_at,
            c.captured_at,c.video_offset_sec,c.dm_state,c.capture_mode,c.possible_duplicate_of,
            c.has_attachment,c.parent_external_comment_id,s.status AS stream_status,
            s.last_heartbeat_at,c.id IN (SELECT id FROM visible_comments) AS current_session,
            (SELECT c.seq-max(other.seq) FROM comments other
              WHERE other.stream_id=c.stream_id AND other.author_key=c.author_key
              AND other.seq<c.seq AND (other.dm_state='replied' OR EXISTS
              (SELECT 1 FROM job_actions d WHERE d.comment_id=other.id
               AND d.action_type='dm' AND d.status='DONE'))) AS previous_dm
        FROM comments c JOIN streams s ON s.id=c.stream_id
        WHERE (:stream IS NULL OR c.stream_id=:stream) AND (:before IS NULL OR c.id<:before)
        AND (:comment IS NULL OR c.id=:comment) {search}
        ORDER BY c.id DESC LIMIT :size
    """),
            {
                "stream": stream,
                "before": before,
                "comment": comment,
                "size": limit + 1,
                "query": query,
                "phrase": '"' + query.replace('"', '""') + '"*',
            },
        )
        .mappings()
        .all()
    )
    items: dict[int, dict[str, Any]] = {r["id"]: dict(r, actions=[]) for r in rows[:limit]}
    if items:
        marks = ",".join("?" for _ in items)
        history = conn.exec_driver_sql(
            f"""
            SELECT id,comment_id,action_type,status,error_code,job_id,
                   json_extract(payload_json,'$.kind') AS printer_kind FROM job_actions
            WHERE comment_id IN ({marks}) ORDER BY id DESC
        """,
            tuple(items),
        ).mappings()
        for action in history:
            items[action["comment_id"]]["actions"].append(dict(action))
    if comment is not None:
        if not items:
            raise QueueError("COMMENT_NOT_FOUND", 404)
        return {"schema_version": 1, **items[comment]}
    next_cursor = (
        base64.b64encode(str(rows[limit - 1]["id"]).encode()).decode()
        if len(rows) > limit
        else None
    )
    return {"schema_version": 1, "comments": list(items.values()), "next_cursor": next_cursor}


def overview(conn: Connection, now: float, fake: bool) -> dict[str, Any]:
    cfg = settings(conn)
    streams = [
        dict(r)
        for r in conn.exec_driver_sql("""
        SELECT id,post_id,label,status,last_heartbeat_at FROM streams
        ORDER BY status,started_at DESC
    """).mappings()
    ]
    health = None
    if conn.exec_driver_sql("SELECT 1 FROM sqlite_temp_master WHERE name='monitor'").first():
        health = conn.exec_driver_sql("""
            SELECT m.state FROM monitor m JOIN streams s ON s.active_session_id=m.session
        """).scalar_one_or_none()
    jobs: dict[str, dict[str, Any]] = {}
    rows = conn.exec_driver_sql("""
        SELECT j.id,j.status,j.run_at,j.comment_id,c.seq,c.author_name,a.id AS action_id,
          a.action_type,a.status AS action_status,a.error_code,
          json_extract(a.payload_json,'$.kind') AS printer_kind,
          json_extract(a.payload_json,'$.rendered_text') AS preview
        FROM jobs j JOIN comments c ON c.id=j.comment_id JOIN job_actions a ON a.job_id=j.id
        WHERE j.status IN ('QUEUED','RUNNING','UNKNOWN') OR j.id IN
        (SELECT job_id FROM job_actions WHERE status='UNKNOWN') OR j.id IN
        (SELECT id FROM jobs ORDER BY rowid DESC LIMIT 12)
        ORDER BY j.rowid DESC,a.id
    """)
    for r in rows:
        job = jobs.setdefault(
            r.id,
            dict(
                job_id=r.id,
                comment_id=r.comment_id,
                seq=r.seq,
                author_name=r.author_name,
                status=r.status,
                run_at=r.run_at,
                actions=[],
                dm_preview=None,
            ),
        )
        job["actions"].append(
            dict(
                id=r.action_id,
                action_type=r.action_type,
                status=r.action_status,
                error_code=r.error_code,
                printer_kind=r.printer_kind,
            )
        )
        if r.preview:
            job["dm_preview"] = r.preview
    used = conn.exec_driver_sql(
        """
        SELECT count(*) FROM job_actions WHERE action_type='dm' AND checkpoint IS NOT NULL
        AND date(finished_at,'unixepoch','localtime')=date(?,'unixepoch','localtime')
    """,
        (now,),
    ).scalar_one()
    return dict(
        schema_version=1,
        server_time=now,
        streams=streams,
        health=health,
        jobs=list(jobs.values()),
        global_pause=cfg.get("global_pause", False),
        dm_enabled=fake,
        cap_reached=used >= cfg.get("dm_daily_cap", 200),
        open_alerts=conn.exec_driver_sql(
            "SELECT count(*) FROM alerts WHERE acknowledged=0"
        ).scalar_one(),
    )
