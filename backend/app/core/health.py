"""Health observations live only for the current capture session."""

import json
from collections import Counter
from datetime import datetime

from sqlalchemy import Connection, text

from ..schemas import Heartbeat
from .clock import utc_iso
from .intent import settings


def alert(
    conn: Connection,
    stamp: str,
    stream: str,
    code: str,
    message: str,
    *,
    action: int | None = None,
    comment: int | None = None,
    severity: str = "warning",
) -> None:
    key = f"action:{action}" if action is not None else f"stream:{stream}:{code}"
    args = {
        "key": key,
        "stamp": stamp,
        "stream": stream,
        "code": code,
        "msg": message,
        "action": action,
        "comment": comment,
        "severity": severity,
    }
    updated = conn.execute(
        text("""
        UPDATE alerts SET count=count+1,last_seen_at=:stamp
        WHERE dedupe_key=:key AND acknowledged=0
    """),
        args,
    )
    if not updated.rowcount:
        conn.execute(
            text("""
            INSERT INTO alerts(severity,code,message,stream_id,comment_id,action_id,
                               dedupe_key,created_at,last_seen_at)
            VALUES (:severity,:code,:msg,:stream,:comment,:action,:key,:stamp,:stamp)
        """),
            args,
        )


def _drift(conn: Connection, now: float, sample: Heartbeat) -> bool:
    primary: Counter[str] = Counter()
    fallback: Counter[str] = Counter()
    for raw in conn.exec_driver_sql("SELECT stats FROM samples WHERE at>?", (now - 300,)).scalars():
        for name, counts in json.loads(raw).items():
            for index, count in counts.items():
                if index == "0":
                    primary[name] += count
                else:
                    fallback[name] += count
    return (sample.external_id_rate is not None and sample.external_id_rate < 0.9) or any(
        count * 4 > primary[name] for name, count in fallback.items()
    )


def observe(conn: Connection, now: float, sample: Heartbeat | None = None) -> str | None:
    active = conn.exec_driver_sql("""
        SELECT s.id,s.active_session_id,s.last_heartbeat_at,c.started_at
        FROM streams s JOIN capture_sessions c ON c.id=s.active_session_id
        WHERE s.status='ACTIVE'
    """).one_or_none()
    if active is None:
        return None
    started = datetime.fromisoformat(active.started_at).timestamp()
    conn.exec_driver_sql("""CREATE TEMP TABLE IF NOT EXISTS monitor(
        session TEXT PRIMARY KEY,state TEXT,empty_since REAL,hidden_since REAL,seen REAL)""")
    conn.exec_driver_sql("CREATE TEMP TABLE IF NOT EXISTS samples(at REAL,stats TEXT)")
    session = active.active_session_id
    previous = conn.exec_driver_sql(
        "SELECT * FROM monitor WHERE session=?", (session,)
    ).one_or_none()
    if previous is None:
        conn.exec_driver_sql("DELETE FROM monitor")
        conn.exec_driver_sql("DELETE FROM samples")
    empty = previous.empty_since if previous else None
    hidden = previous.hidden_since if previous else None
    seen = previous.seen if previous else started
    if sample is None:
        last = active.last_heartbeat_at if active.last_heartbeat_at is not None else started
        if now - last <= 15:
            return previous.state if previous else None
        state = "EXT_OFFLINE"
    else:
        conn.exec_driver_sql("DELETE FROM samples WHERE at<=?", (now - 300,))
        conn.exec_driver_sql(
            "INSERT INTO samples VALUES (?,?)", (now, json.dumps(sample.selector_stats))
        )
        if sample.visible_comment_nodes:
            empty = None
        elif empty is None:
            empty = now
        if sample.tab_state != "hidden":
            hidden = None
        elif hidden is None:
            hidden = now
        if sample.last_comment_seen_at is not None:
            seen = max(seen, min(now, sample.last_comment_seen_at))
        stall = settings(conn).get("stall_warn_sec", 120)
        if sample.tab_state in ("frozen", "discarded") or (
            hidden is not None and now - hidden > stall
        ):
            state = "TAB_DISCARDED"
        elif sample.sort_newest is False:
            state = "SORT_NOT_NEWEST"
        elif empty is not None and now - empty > 30:
            state = "SELECTORS_BROKEN"
        elif _drift(conn, now, sample):
            state = "SELECTOR_DRIFT"
        elif sample.visible_comment_nodes and now - seen >= stall:
            state = "CAPTURE_STALLED"
        else:
            state = "OK"
    conn.exec_driver_sql(
        "INSERT OR REPLACE INTO monitor VALUES (?,?,?,?,?)", (session, state, empty, hidden, seen)
    )
    if not previous or previous.state != state:
        if state != "OK":
            alert(conn, utc_iso(now), active.id, state, "Capture health requires attention")
        if conn.info.get("event_outbox"):
            conn.exec_driver_sql(
                "INSERT INTO outbox VALUES ('stream.health',?)",
                (json.dumps({"stream_id": active.id, "state": state}),),
            )
    return str(state)
