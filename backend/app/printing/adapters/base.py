"""Raster-only printer contracts. No application or storage dependencies."""

import asyncio
from abc import ABC, abstractmethod
from dataclasses import dataclass
from time import monotonic
from typing import Literal

from PIL import Image

type ErrorCode = Literal["PRINTER_OFFLINE", "PAPER_OUT", "TIMEOUT", "ADAPTER_ERROR"]


@dataclass(frozen=True)
class PrintResult:
    ok: bool
    error_code: ErrorCode | None
    # None means a driver call was interrupted with unknown progress. Never retry it.
    bytes_sent: int | None


@dataclass
class Progress:
    sent: int | None = 0


class PrinterFault(Exception):
    def __init__(self, code: ErrorCode):
        self.code = code
        super().__init__(code)


class PrinterAdapter(ABC):
    def print_raster(self, raster: Image.Image) -> PrintResult:
        progress = Progress()
        try:
            if raster.mode != "1" or min(raster.size) < 1:
                raise PrinterFault("ADAPTER_ERROR")
            self._write(raster, progress)
            return PrintResult(True, None, progress.sent)
        except PrinterFault as exc:
            return PrintResult(False, exc.code, progress.sent)
        except TimeoutError:
            return PrintResult(False, "TIMEOUT", progress.sent)
        except ConnectionError:
            return PrintResult(False, "PRINTER_OFFLINE", progress.sent)
        except Exception:
            return PrintResult(False, "ADAPTER_ERROR", progress.sent)

    @abstractmethod
    def _write(self, raster: Image.Image, progress: Progress) -> None: ...


class PrinterPool:
    """A timeout never frees a printer while its blocking driver is still running."""

    def __init__(self):
        self._locks: dict[str, asyncio.Lock] = {}

    def busy(self, printer_id: str) -> bool:
        lock = self._locks.get(printer_id)
        return lock is not None and lock.locked()

    async def submit(
        self, printer_id: str, adapter: PrinterAdapter, raster: Image.Image, timeout_sec: float = 10
    ) -> PrintResult:
        lock = self._locks.setdefault(printer_id, asyncio.Lock())
        deadline = monotonic() + timeout_sec

        def dispatch(image: Image.Image) -> PrintResult:
            if monotonic() >= deadline:
                return PrintResult(False, "TIMEOUT", 0)
            return adapter.print_raster(image)

        task = None
        try:
            async with asyncio.timeout(timeout_sec):
                await lock.acquire()
                try:
                    task = asyncio.get_running_loop().run_in_executor(None, dispatch, raster.copy())
                except BaseException:
                    lock.release()
                    raise
                task.add_done_callback(lambda _: lock.release())
                return await asyncio.shield(task)
        except TimeoutError:
            return PrintResult(False, "TIMEOUT", None if task is not None else 0)
