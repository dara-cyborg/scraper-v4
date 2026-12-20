"""Driver-managed Windows printing at native bitmap resolution."""

from contextlib import suppress
from dataclasses import dataclass

from PIL import Image

from .base import PrinterAdapter, PrinterFault, Progress
from .windows_raw import open_queue


def driver():
    import win32ui
    from PIL import ImageWin

    return win32ui.CreateDC(), ImageWin.Dib


@dataclass
class WindowsGDI(PrinterAdapter):
    queue: str

    def _write(self, raster: Image.Image, progress: Progress) -> None:
        with open_queue(self.queue):
            dc, dib = driver()
            try:
                dc.CreatePrinterDC(self.queue)
                # HORZRES and VERTRES are the printable area in device pixels.
                if raster.width > dc.GetDeviceCaps(8) or raster.height > dc.GetDeviceCaps(10):
                    raise PrinterFault("ADAPTER_ERROR")
                bitmap = dib(raster.convert("L"))
                dc.StartDoc("Comment Hub")
                try:
                    dc.StartPage()
                    progress.sent = None
                    bitmap.draw(dc.GetHandleOutput(), (0, 0, *raster.size))
                    # GDI exposes no transport byte count. Count submitted one-bit data.
                    progress.sent = len(raster.tobytes())
                    dc.EndPage()
                    dc.EndDoc()
                except Exception:
                    with suppress(Exception):
                        dc.AbortDoc()
                    raise
            finally:
                dc.DeleteDC()
