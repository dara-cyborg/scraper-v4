"""Windows RAW pass-through. Driver modules are loaded only for a print attempt."""

import sys
from contextlib import contextmanager, suppress
from dataclasses import dataclass

from PIL import Image

from .base import PrinterAdapter, PrinterFault, Progress
from .escpos import strips


def spooler():
    if sys.platform != "win32":
        raise PrinterFault("PRINTER_OFFLINE")
    import win32print

    return win32print


@contextmanager
def open_queue(name: str):
    api = spooler()
    try:
        handle = api.OpenPrinter(name)
    except Exception as exc:
        raise PrinterFault("PRINTER_OFFLINE") from exc
    try:
        status = api.GetPrinter(handle, 2)["Status"]
        if status & api.PRINTER_STATUS_PAPER_OUT:
            raise PrinterFault("PAPER_OUT")
        if status & (api.PRINTER_STATUS_OFFLINE | api.PRINTER_STATUS_NOT_AVAILABLE):
            raise PrinterFault("PRINTER_OFFLINE")
        yield api, handle
    finally:
        api.ClosePrinter(handle)


@dataclass
class WindowsRaw(PrinterAdapter):
    queue: str
    feed_lines: int = 0
    cut: bool = False

    def _write(self, raster: Image.Image, progress: Progress) -> None:
        with open_queue(self.queue) as (api, handle):
            api.StartDocPrinter(handle, 1, ("Comment Hub", None, "RAW"))
            try:
                api.StartPagePrinter(handle)
                for block in strips(raster, feed_lines=self.feed_lines, cut=self.cut):
                    while block:
                        # If the call raises, the spooler may have accepted some bytes.
                        previous = progress.sent
                        if not previous:
                            progress.sent = None
                        count = api.WritePrinter(handle, block)
                        if not 0 <= count <= len(block):
                            raise PrinterFault("ADAPTER_ERROR")
                        progress.sent = previous + count
                        if count == 0:
                            raise PrinterFault("ADAPTER_ERROR")
                        block = block[count:]
                api.EndPagePrinter(handle)
                api.EndDocPrinter(handle)
            except Exception:
                with suppress(Exception):
                    api.AbortPrinter(handle)
                raise
