import socket
from dataclasses import dataclass
from time import monotonic

from PIL import Image

from .base import PrinterAdapter, PrinterFault, Progress
from .escpos import strips


@dataclass
class NetworkTCP(PrinterAdapter):
    host: str
    port: int = 9100
    feed_lines: int = 0
    cut: bool = False
    timeout: float = 5

    def _write(self, raster: Image.Image, progress: Progress) -> None:
        deadline = monotonic() + self.timeout
        try:
            with socket.create_connection((self.host, self.port), timeout=self.timeout) as conn:
                for block in strips(raster, feed_lines=self.feed_lines, cut=self.cut):
                    pending = memoryview(block)
                    while pending:
                        remaining = deadline - monotonic()
                        if remaining <= 0:
                            raise TimeoutError
                        conn.settimeout(remaining)
                        count = conn.send(pending)
                        if not count:
                            raise ConnectionError
                        progress.sent += count
                        pending = pending[count:]
        except TimeoutError:
            raise
        except OSError as exc:
            raise PrinterFault("PRINTER_OFFLINE") from exc
