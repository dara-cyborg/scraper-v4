"""Dispatch immutable print snapshots outside the database writer."""

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from PIL import Image
from sqlalchemy import Connection

from ..core.clock import Clock
from ..core.job_state import JobState
from ..db import Database
from .adapters.base import PrinterAdapter, PrinterPool, PrintResult
from .adapters.html_preview import HtmlPreview
from .adapters.network_tcp import NetworkTCP
from .adapters.windows_gdi import WindowsGDI
from .adapters.windows_raw import WindowsRaw
from .renderers.pillow_raqm import TicketRenderer
from .ticket import PrintTicket


def adapter_for(payload: dict[str, Any]) -> PrinterAdapter:
    config = payload["config"]
    feed = config.get("feed_lines", 0)
    cut = config.get("cut", False)
    match payload["kind"]:
        case "html":
            return HtmlPreview()
        case "tcp":
            return NetworkTCP(config["host"], config.get("port", 9100), feed, cut)
        case "windows_raw":
            return WindowsRaw(config["queue"], feed, cut)
        case "windows_gdi":
            return WindowsGDI(config["queue"])
        case _:
            raise ValueError("Unknown printer type")


def render_snapshot(payload: dict[str, Any]) -> Image.Image:
    cfg = payload["config"]
    renderer = TicketRenderer(
        width_px=cfg.get("width_px", 384), min_font_px=cfg.get("min_font_px", 24)
    )
    return renderer.render(PrintTicket.from_payload(payload))


@dataclass(frozen=True)
class Candidate:
    action: int
    stream: str
    printer: str
    payload: str


class PrintWorker:
    def __init__(
        self,
        db: Database,
        clock: Clock,
        factory: Callable[[dict[str, Any]], PrinterAdapter] = adapter_for,
    ):
        self.db = db
        self.clock = clock
        self.factory = factory
        self.pool = PrinterPool()

    def candidate(self, c: Connection) -> Candidate | None:
        now = self.clock.now()
        rows = c.exec_driver_sql(
            """
            SELECT a.id,a.stream_id,json_extract(a.payload_json,'$.printer_id') AS printer,
                   a.payload_json FROM job_actions a JOIN jobs j ON j.id=a.job_id
            WHERE a.status='PENDING' AND a.action_type='print' AND j.status='RUNNING'
              AND j.run_at<=? AND a.next_attempt_at<=? AND a.expires_at>?
              AND a.attempts<a.max_attempts AND NOT EXISTS (
                  SELECT 1 FROM settings WHERE key='global_pause' AND value_json='true')
              AND NOT EXISTS (SELECT 1 FROM job_actions p WHERE p.action_type='print'
                   AND p.status='CLAIMED' AND json_extract(p.payload_json,'$.printer_id')
                   IS json_extract(a.payload_json,'$.printer_id'))
            ORDER BY max(j.run_at,a.next_attempt_at),a.id
        """,
            (now, now, now),
        )
        for row in rows:
            if not self.pool.busy(row.printer):
                return Candidate(row.id, row.stream_id, row.printer, row.payload_json)
        return None

    async def once(self) -> bool:
        item = await self.db.write(self.candidate)
        if item is None:
            return False
        # Preparation is side-effect free. A pause, cancel or expiry while rendering
        # can still win the atomic claim immediately before dispatch.
        try:
            payload = json.loads(item.payload)
            adapter = self.factory(payload)
            raster = await asyncio.to_thread(render_snapshot, payload)
        except Exception:
            raster = None
        token = await self.db.write(
            lambda c: JobState(c, self.clock).claim(item.action, "print-worker", stream=item.stream)
        )
        if token is None:
            return False
        if raster is None:
            result = PrintResult(False, "ADAPTER_ERROR", 0)
        else:
            try:
                result = await self.pool.submit(item.printer, adapter, raster)
            except Exception:
                # A driver may have accepted data before an unexpected failure.
                result = PrintResult(False, "ADAPTER_ERROR", None)
        await self.db.write(
            lambda c: JobState(c, self.clock).report_print(
                item.action,
                token,
                ok=result.ok,
                code=result.error_code,
                bytes_sent=result.bytes_sent,
            )
        )
        return True

    async def run(self) -> None:
        while True:
            if not await self.once():
                await asyncio.sleep(0.2)
