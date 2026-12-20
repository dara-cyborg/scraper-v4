"""ESC/POS GS v 0, normal scale. Black dots are high bits, left to right."""

from collections.abc import Iterator
from struct import pack

from PIL import Image


def strips(raster: Image.Image, *, feed_lines: int = 0, cut: bool = False) -> Iterator[bytes]:
    width, height = raster.size
    stride = (width + 7) // 8
    if raster.mode != "1" or not 1 <= stride <= 65535 or height < 1:
        raise ValueError("Invalid one-bit raster dimensions")
    if type(feed_lines) is not int or not 0 <= feed_lines <= 255 or type(cut) is not bool:
        raise ValueError("Invalid feed or cut setting")
    for y in range(0, height, 128):
        rows = min(height - y, 128)
        # Invert before packing so the last byte is padded with white, never ink.
        data = (
            raster.crop((0, y, width, y + rows))
            .convert("L")
            .point(lambda px: 0 if px else 255, "1")
            .tobytes()
        )
        yield b"\x1dv0\x00" + pack("<HH", stride, rows) + data
    if feed_lines:
        yield b"\x1bd" + bytes([feed_lines])
    if cut:
        yield b"\x1dV\x00"
