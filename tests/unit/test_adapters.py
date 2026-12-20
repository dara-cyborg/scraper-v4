import asyncio
import sys
from threading import Event
from unittest.mock import Mock

import pytest
from PIL import Image

from app.printing.adapters import network_tcp, windows_gdi, windows_raw
from app.printing.adapters.base import PrinterPool, PrintResult
from app.printing.adapters.escpos import strips
from app.printing.adapters.fake import FakePrinter
from app.printing.adapters.html_preview import HtmlPreview
from app.printing.adapters.network_tcp import NetworkTCP
from app.printing.adapters.windows_gdi import WindowsGDI
from app.printing.adapters.windows_raw import WindowsRaw


def image():
    raster = Image.new("1", (9, 1), 255)
    for x in (0, 2, 7, 8):
        raster.putpixel((x, 0), 0)
    return raster


SMALL = b"\x1dv0\x00\x02\x00\x01\x00\xa1\x80"


def test_polarity_byte_order_and_padding():
    assert list(strips(image())) == [SMALL]
    assert list(strips(Image.new("1", (2049, 1), 255))) == [
        b"\x1dv0\x00\x01\x01\x01\x00" + bytes(257)
    ]
    with pytest.raises(ValueError):
        list(strips(image(), feed_lines=256))


async def test_real_loopback_stream():
    received = asyncio.get_running_loop().create_future()

    async def printer(reader, writer):
        try:
            received.set_result(await reader.read())
        finally:
            writer.close()
            await writer.wait_closed()

    raster = Image.new("1", (384, 257), 255)
    raster.putpixel((0, 0), 0)
    raster.putpixel((383, 127), 0)
    raster.putpixel((8, 128), 0)
    raster.putpixel((16, 256), 0)
    header = b"\x1dv0\x00\x30\x00"
    expected = (
        header
        + b"\x80\x00"
        + b"\x80"
        + bytes(6142)
        + b"\x01"
        + header
        + b"\x80\x00"
        + b"\x00\x80"
        + bytes(6142)
        + header
        + b"\x01\x00"
        + b"\x00\x00\x80"
        + bytes(45)
        + b"\x1bd\x03\x1dV\x00"
    )
    async with await asyncio.start_server(printer, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        adapter = NetworkTCP("127.0.0.1", port, feed_lines=3, cut=True)
        result = await PrinterPool().submit("test", adapter, raster)
        assert result == PrintResult(True, None, len(expected))
        assert await asyncio.wait_for(received, 3) == expected


@pytest.mark.parametrize(
    ("failure", "code"), [(TimeoutError(), "TIMEOUT"), (ConnectionResetError(), "PRINTER_OFFLINE")]
)
def test_partial_network_write(monkeypatch, failure, code):
    from contextlib import nullcontext

    conn = Mock()
    conn.send.side_effect = [4, failure]
    monkeypatch.setattr(network_tcp.socket, "create_connection", lambda *a, **kw: nullcontext(conn))
    assert NetworkTCP("127.0.0.1").print_raster(image()) == PrintResult(False, code, 4)
    assert bytes(conn.send.call_args.args[0]) == SMALL[4:]


@pytest.fixture
def api(monkeypatch):
    spool = Mock(
        PRINTER_STATUS_PAPER_OUT=16, PRINTER_STATUS_OFFLINE=128, PRINTER_STATUS_NOT_AVAILABLE=4096
    )
    spool.GetPrinter.return_value = {"Status": 0}
    monkeypatch.setattr(windows_raw, "spooler", lambda: spool)
    return spool


def test_windows_raw(api):
    output = bytearray()

    def partial(handle, data):
        output.extend(data[:3])
        return len(data[:3])

    api.WritePrinter.side_effect = partial
    result = WindowsRaw("synthetic").print_raster(image())
    assert result == PrintResult(True, None, len(SMALL))
    assert output == SMALL
    assert api.StartDocPrinter.call_args.args[2][2] == "RAW"
    api.EndDocPrinter.assert_called_once()
    api.ClosePrinter.assert_called_once()


@pytest.mark.parametrize(
    ("steps", "count"), [([0], 0), ([3, RuntimeError()], 3), ([RuntimeError()], None)]
)
def test_raw_abort(api, steps, count):
    api.WritePrinter.side_effect = steps
    assert WindowsRaw("synthetic").print_raster(image()) == PrintResult(
        False, "ADAPTER_ERROR", count
    )
    api.AbortPrinter.assert_called_once()
    api.EndDocPrinter.assert_not_called()
    api.ClosePrinter.assert_called_once()


@pytest.mark.parametrize("adapter", [WindowsRaw, WindowsGDI])
@pytest.mark.parametrize(("status", "code"), [(16, "PAPER_OUT"), (128, "PRINTER_OFFLINE")])
def test_status_before_output(api, adapter, status, code):
    api.GetPrinter.return_value = {"Status": status}
    assert adapter("synthetic").print_raster(image()) == PrintResult(False, code, 0)
    api.StartDocPrinter.assert_not_called()
    api.ClosePrinter.assert_called_once()


@pytest.mark.parametrize("failure", [False, True])
def test_gdi_lifecycle(api, monkeypatch, failure):
    dc, dib = Mock(), Mock()
    dc.GetDeviceCaps.return_value = 384
    if failure:
        dib.return_value.draw.side_effect = RuntimeError
    monkeypatch.setattr(windows_gdi, "driver", lambda: (dc, dib))
    result = WindowsGDI("synthetic").print_raster(image())
    dib.return_value.draw.assert_called_once_with(dc.GetHandleOutput.return_value, (0, 0, 9, 1))
    if failure:
        assert result == PrintResult(False, "ADAPTER_ERROR", None)
        dc.AbortDoc.assert_called_once()
    else:
        assert result == PrintResult(True, None, 2)
        dc.EndPage.assert_called_once()
        dc.EndDoc.assert_called_once()
    dc.DeleteDC.assert_called_once()
    api.ClosePrinter.assert_called_once()


@pytest.mark.skipif(sys.platform != "win32", reason="Native pywin32 driver imports require Windows")
def test_windows_native_imports_without_printing():
    assert callable(windows_raw.spooler().WritePrinter)
    import win32ui
    from PIL import ImageWin

    assert callable(win32ui.CreateDC) and callable(ImageWin.Dib)


def test_platform_guard(monkeypatch):
    monkeypatch.setattr(windows_raw.sys, "platform", "linux")
    for adapter in (WindowsRaw, WindowsGDI):
        assert adapter("synthetic").print_raster(image()) == PrintResult(
            False, "PRINTER_OFFLINE", 0
        )


def test_preview_and_fake():
    preview = HtmlPreview()
    assert preview.print_raster(image()) == PrintResult(True, None, 2)
    assert 'width="58mm"' in preview.html
    assert "M0 0.5h1M2 0.5h1M7 0.5h2" in preview.html
    fake = FakePrinter([PrintResult(False, "TIMEOUT", 1)])
    assert fake.print_raster(image()) == PrintResult(False, "TIMEOUT", 1)
    assert fake.print_raster(image()).ok
    assert fake.print_raster(Image.new("RGB", (9, 1))) == PrintResult(False, "ADAPTER_ERROR", 0)
    assert len(fake.attempts) == 2


async def test_timeout_serializes_until_worker_exits():
    entered = Event()
    release = Event()

    class SlowFake(FakePrinter):
        def _write(self, raster, progress):
            entered.set()
            assert release.wait(5)
            super()._write(raster, progress)

    pool = PrinterPool()
    slow = SlowFake()
    fast = FakePrinter()
    try:
        first = await pool.submit("main", slow, image(), timeout_sec=0.2)
        assert entered.is_set()
        assert first == PrintResult(False, "TIMEOUT", None)
        assert (await pool.submit("other", fast, image())).ok
        assert await pool.submit("main", fast, image(), timeout_sec=0.03) == PrintResult(
            False, "TIMEOUT", 0
        )
        assert len(fast.attempts) == 1
    finally:
        release.set()
    assert (await pool.submit("main", fast, image())).ok
    assert len(slow.attempts) == 1 and len(fast.attempts) == 2
