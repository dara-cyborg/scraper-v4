"""Snapshot operator intent without calling a printer or a messaging executor."""

import json
import re
from string import Formatter
from typing import Any

from sqlalchemy import Connection, text


class QueueError(Exception):
    def __init__(self, code: str, status: int = 409):
        self.code = code
        self.status = status
        super().__init__(code)


def settings(conn: Connection) -> dict[str, Any]:
    return {k: json.loads(v) for k, v in conn.execute(text("SELECT key,value_json FROM settings"))}


def clean(value: str, limit: int = 0) -> str:
    value = re.sub(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", " ", value)
    value = re.sub(r"(?i)(?:[a-z][a-z0-9+.-]*://|www\.)\S+", "", value)
    value = " ".join(value.split())
    return value[: limit - 1] + "\u2026" if limit and len(value) > limit else value


def render(template: str, name: str, body: str, seq: int) -> str:
    name = clean(name, 60)
    fields = {
        "author_name": name,
        "author_first_name": name.partition(" ")[0],
        "comment_text": clean(body, 200),
        "receipt_no": str(seq),
    }
    # Substitute once. Braces in field values are literal, never parsed as templates.
    parts = []
    try:
        for literal, key, spec, conversion in Formatter().parse(template):
            parts.append(literal)
            if key is not None:
                if spec or conversion or key not in fields:
                    raise ValueError
                parts.append(fields[key])
    except ValueError as exc:
        raise QueueError("INVALID_TEMPLATE", 422) from exc
    message = clean("".join(parts))
    if not message:
        raise QueueError("INVALID_TEMPLATE", 422)
    return message


def payloads(
    conn: Connection, comment_id: int, kinds: set[str], config: dict[str, Any], fake_dm: bool
) -> dict[str, dict[str, Any]]:
    row = conn.execute(
        text("""
        SELECT c.*,s.label AS stream_label,s.status AS stream_status
        FROM comments c JOIN streams s ON c.stream_id=s.id
        WHERE c.id=:id
    """),
        {"id": comment_id},
    ).one_or_none()
    if not row:
        raise QueueError("COMMENT_NOT_FOUND", 404)
    body = row.edited_text if row.edited_text is not None else row.text
    result: dict[str, dict[str, Any]] = {}
    if "dm" in kinds:
        # TODO(B6): only the injected fake may queue DMs until Phase 0 approval.
        if not fake_dm:
            raise QueueError("SELECTOR_PROFILE_NOT_APPROVED")
        if row.stream_status != "ACTIVE" or row.dm_state != "available":
            raise QueueError("DM_UNAVAILABLE")
        if conn.execute(
            text("""
            SELECT 1 FROM job_actions WHERE comment_id=:id AND action_type='dm'
            AND status IN ('UNKNOWN','DONE') LIMIT 1
        """),
            {"id": comment_id},
        ).first():
            raise QueueError("DM_REVIEW_REQUIRED")
        template = config.get(
            "dm_template", "Hi {author_name}, thanks for your order! We'll confirm shortly."
        )
        result["dm"] = {"rendered_text": render(template, row.author_name, body, row.seq)}
    if "print" in kinds:
        printer = conn.execute(
            text("""
            SELECT id,kind,config_json FROM printers WHERE is_default=1 ORDER BY id LIMIT 1
        """)
        ).one_or_none()
        # TODO(B5): default to a preview until a printer is configured.
        result["print"] = {
            "printer_id": printer.id if printer else "html_preview",
            "kind": printer.kind if printer else "html",
            "config": json.loads(printer.config_json) if printer else {"width_px": 384},
            "receipt_no": row.seq,
            "stream_label": row.stream_label,
            "video_offset_sec": row.video_offset_sec,
            "copies": 1,
            "author_name": row.author_name,
            "text": body,
            "edited": row.edited_text is not None,
            "captured_at": row.captured_at,
            "text_lang": row.text_lang,
            "has_attachment": bool(row.has_attachment),
        }
    return result
