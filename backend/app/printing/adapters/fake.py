from collections import deque
from collections.abc import Iterable

from PIL import Image

from .base import PrinterAdapter, PrinterFault, PrintResult, Progress


class FakePrinter(PrinterAdapter):
    def __init__(self, results: Iterable[PrintResult] = ()):
        self.results = deque(results)
        self.attempts: list[Image.Image] = []

    def _write(self, raster: Image.Image, progress: Progress) -> None:
        self.attempts.append(raster.copy())
        if not self.results:
            progress.sent = len(raster.tobytes())
            return
        result = self.results.popleft()
        progress.sent = result.bytes_sent
        if not result.ok:
            raise PrinterFault(result.error_code or "ADAPTER_ERROR")
