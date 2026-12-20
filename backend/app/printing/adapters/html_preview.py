"""Self-contained, 58 mm HTML proof. Hold only the latest preview in memory."""

from dataclasses import dataclass, field
from itertools import groupby

from PIL import Image

from .base import PrinterAdapter, Progress


@dataclass
class HtmlPreview(PrinterAdapter):
    html: str = field(default="", init=False, repr=False)

    def _write(self, raster: Image.Image, progress: Progress) -> None:
        # Consecutive black dots become one horizontal SVG segment per run.
        width, height = raster.size
        pixels = raster.tobytes()
        stride = (width + 7) // 8
        segments = []
        for y in range(height):
            x = 0
            dots = (pixels[y * stride + i // 8] & (128 >> (i % 8)) != 0 for i in range(width))
            for white, group in groupby(dots):
                length = sum(1 for _ in group)
                if not white:
                    segments.append(f"M{x} {y}.5h{length}")
                x += length
        self.html = (
            '<!doctype html><html lang="en"><meta charset="utf-8"><title>58 mm preview</title>'
            f'<body><svg xmlns="http://www.w3.org/2000/svg" width="58mm" '
            f'height="{58 * height / width:.4f}mm" viewBox="0 0 {width} {height}" '
            'shape-rendering="crispEdges"><rect width="100%" height="100%" fill="white"/>'
            f'<path stroke="black" d="{"".join(segments)}"/></svg></body></html>'
        )
        progress.sent = len(pixels)
