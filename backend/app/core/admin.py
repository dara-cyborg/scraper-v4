"""Operator settings, retention and deliberately limited exports."""

import base64
import csv
import io
import json
from typing import Any

from sqlalchemy import Connection, text

from ..schemas import Preferences
from .clock import utc_iso
from .intent import QueueError, render, settings


def preferences(conn: Connection) -> dict[str, Any]:
    cfg = settings(conn)
    defaults = Preferences().model_dump(by_alias=True)
    values = {key: cfg.get(key, value) for key, value in defaults.items()}
    return {
        "schema_version": 1,
        "settings": values,
        "global_pause": cfg.get("global_pause", False),
        "dm_enabled": False,
    }


def configure(conn: Connection, now: float, changes: Preferences) -> dict[str, Any]:
    values = changes.model_dump(exclude_unset=True, by_alias=True)
    if "dm_template" in values:
        render(values["dm_template"], "Buyer", "Item", 1)
    for k, v in values.items():
        conn.exec_driver_sql(
            """
            INSERT INTO settings VALUES (?,?,?) ON CONFLICT(key) DO UPDATE SET
            value_json=excluded.value_json,updated_at=excluded.updated_at
        """,
            (k, json.dumps(v), utc_iso(now)),
        )
    return preferences(conn)


def alerts(conn: Connection, limit: int, cursor: str | None) -> dict[str, Any]:
    before = None
    if cursor is not None:
        try:
            before = int(base64.b64decode(cursor, validate=True))
            if not 0 < before < 2**63:
                raise ValueError
        except ValueError as exc:
            raise QueueError("INVALID_CURSOR", 422) from exc
    rows = (
        conn.exec_driver_sql(
            """
        SELECT * FROM alerts WHERE (? IS NULL OR id<?) ORDER BY id DESC LIMIT ?
    """,
            (before, before, limit + 1),
        )
        .mappings()
        .all()
    )
    next_cursor = None
    if len(rows) > limit:
        next_cursor = base64.b64encode(str(rows[limit - 1]["id"]).encode()).decode()
    return {
        "schema_version": 1,
        "alerts": [dict(r) for r in rows[:limit]],
        "next_cursor": next_cursor,
    }


def acknowledge(conn: Connection, alert_id: int) -> dict[str, Any]:
    changed = conn.exec_driver_sql("UPDATE alerts SET acknowledged=1 WHERE id=?", (alert_id,))
    if not changed.rowcount:
        raise QueueError("ALERT_NOT_FOUND", 404)
    return {"schema_version": 1, "acknowledged": True}


def purge(conn: Connection, now: float) -> dict[str, int]:
    days = settings(conn).get("retention_days", 30)
    result = {"schema_version": 1, "purged_streams": 0}
    if not days:
        return result
    cutoff = now - days * 86400
    ids = (
        conn.exec_driver_sql(
            """
        SELECT id FROM streams s WHERE status='ENDED' AND unixepoch(ended_at)<?
        AND NOT EXISTS (SELECT 1 FROM job_actions a WHERE a.stream_id=s.id
          AND (a.status IN ('PENDING','CLAIMED','UNKNOWN') OR a.finished_at>=?))
    """,
            (cutoff, cutoff),
        )
        .scalars()
        .all()
    )
    for stream in ids:
        conn.exec_driver_sql(
            """
            DELETE FROM audit_log WHERE event='dm.reconciled' AND ref IN
            (SELECT cast(id AS TEXT) FROM job_actions WHERE stream_id=?)
        """,
            (stream,),
        )
        for table in ("alerts", "job_actions", "jobs", "comments", "capture_sessions"):
            conn.execute(text(f"DELETE FROM {table} WHERE stream_id=:stream"), {"stream": stream})
        conn.exec_driver_sql("DELETE FROM streams WHERE id=?", (stream,))
    result["purged_streams"] = len(ids)
    return result


def diagnostics(conn: Connection) -> dict[str, Any]:
    # No raw logs, config values, free text, identifiers or paths in this allowlist.
    counts = {
        table: conn.exec_driver_sql(f"SELECT count(*) FROM {table}").scalar_one()
        for table in ("streams", "comments", "jobs", "job_actions", "alerts")
    }
    return {
        "schema_version": 1,
        "counts": counts,
        "global_pause": bool(settings(conn).get("global_pause")),
        "open_alerts": conn.exec_driver_sql(
            "SELECT count(*) FROM alerts WHERE acknowledged=0"
        ).scalar_one(),
    }


def _cell(value: object) -> object:
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def export(conn: Connection) -> str:
    output = io.StringIO(newline="")
    writer = csv.writer(output, quoting=csv.QUOTE_ALL)
    rows = conn.exec_driver_sql("""
        SELECT stream_id,seq,author_name,coalesce(edited_text,text) AS comment,
               dm_state,capture_mode,captured_at,deleted_at
        FROM comments ORDER BY stream_id,seq
    """)
    writer.writerow(rows.keys())
    for row in rows:
        writer.writerow([_cell(v) for v in row])
    return output.getvalue()
