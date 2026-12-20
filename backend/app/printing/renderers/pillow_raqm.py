"""Script-aware, one-bit thermal ticket renderer."""

import json
from functools import lru_cache
from itertools import groupby
from math import ceil
from pathlib import Path

import regex
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFont, features

from ..ticket import PrintTicket

ROOT = Path(__file__).resolve().parents[1]
LAYOUT = json.loads((ROOT / "ticket_layout.json").read_text(encoding="utf-8-sig"))
FONTS = {"latin": "NotoSans", "km": "NotoSansKhmer", "zh": "NotoSansSC"}
EMOJI = regex.compile(r"[\p{Extended_Pictographic}\p{Emoji_Presentation}\p{Emoji_Modifier}]")
CLUSTER = regex.compile(r"\X")
KHMER = regex.compile(r"\p{Script=Khmer}")
HAN = regex.compile(r"[\p{Script=Han}\u3000-\u303f\uff01-\uff60]")
JOINERS = "\u200b\u200c\u200d"


def strip_emoji(value: str) -> str:
    # Preserve joiners touching text even if a neighboring emoji spans several code points.
    result = []
    for m in CLUSTER.finditer(value):
        part = m.group()
        if EMOJI.search(part):
            if part.endswith(tuple(JOINERS)) and m.end() < len(value):
                after = value[m.end()]
                if KHMER.match(after) or HAN.match(after):
                    result.append(part[-1])
            continue
        result.append(regex.sub(r"[\ufe0e\ufe0f\u20e3]", "", part))
    return "".join(result)


def font_path(script: str) -> Path:
    return ROOT.parents[1] / "fonts" / (FONTS[script] + ".ttf")


@lru_cache(maxsize=3)
def coverage(script: str) -> frozenset[int]:
    with TTFont(font_path(script), lazy=True) as face:
        return frozenset(face.getBestCmap())


def clusters(value: str):
    for cluster in CLUSTER.findall(strip_emoji(value)):
        if cluster in ("\r", "\n", "\r\n"):
            yield "break", "\n"
            continue
        if cluster == "\t":
            cluster = " "
        script = "km" if KHMER.search(cluster) else "zh" if HAN.search(cluster) else "latin"
        codes = {ord(ch) for ch in cluster if ch not in JOINERS}
        for candidate in dict.fromkeys((script, "latin", "zh", "km")):
            if codes <= coverage(candidate):
                yield candidate, cluster
                break


def runs(items):
    for script, group in groupby(items, key=lambda item: item[0]):
        yield script, "".join(part for _, part in group)


class TicketRenderer:
    def __init__(
        self, width_px: int = LAYOUT["width_px"], min_font_px: int = LAYOUT["min_font_px"]
    ):
        if not features.check("raqm"):
            raise RuntimeError("Khmer requires Pillow with Raqm. Run make setup and restart.")
        if width_px < 128 or width_px > 4096 or not 24 <= min_font_px <= 96:
            raise ValueError("Unsupported thermal raster or font size")
        self.width = width_px
        self.minimum = min_font_px
        self.margin = LAYOUT["margin_px"]
        self.available = width_px - 2 * self.margin
        self.fonts = {}

    def font(self, script, size, bold=False):
        key = script, max(self.minimum, size), bold
        if key not in self.fonts:
            face = ImageFont.truetype(
                font_path(script), key[1], layout_engine=ImageFont.Layout.RAQM
            )
            axes = face.get_variation_axes()
            face.set_variation_by_axes([650 if bold else 500] + [a["default"] for a in axes[1:]])
            self.fonts[key] = face
        return self.fonts[key]

    def measure(self, items, size, bold=False):
        # Draw all runs on the same baseline, accounting for left/right ink overhang.
        x = 0
        left = right = 0
        top = -size
        bottom = 0
        parts = []
        for script, value in runs(items):
            face = self.font(script, size, bold)
            a, b, c, d = face.getbbox(value, anchor="ls")
            left = min(left, x + a)
            top = min(top, b)
            right = max(right, x + c)
            bottom = max(bottom, d)
            parts.append((x, value, face))
            x += ceil(face.getlength(value))
        return max(x, right) - left, top, bottom, [(x - left, v, f) for x, v, f in parts]

    def wrap(self, value, size, bold=False):
        line = []
        for item in clusters(value):
            if item[0] == "break":
                yield line
                line = []
                continue
            while self.measure(line + [item], size, bold)[0] > self.available:
                if not line:
                    raise ValueError("A complete grapheme exceeds the printable width")
                cut = next(
                    (i + 1 for i in range(len(line) - 1, -1, -1) if line[i][1] in (" ", "\u200b")),
                    len(line),
                )
                yield line[:cut]
                line = line[cut:]
            line.append(item)
        if line:
            yield line

    def line(self, items, size, bold=False, right=False):
        width, top, bottom, parts = self.measure(items, size, bold)
        result = Image.new("L", (self.available, bottom - top + LAYOUT["line_gap_px"]), 255)
        draw = ImageDraw.Draw(result)
        start = self.available - width if right else 0
        for x, value, face in parts:
            draw.text((start + x, -top), value, font=face, fill=0, anchor="ls")
        return result

    def render(self, ticket: PrintTicket) -> Image.Image:
        gap = LAYOUT["rule_gap_px"]
        rule = Image.new("L", (self.available, 2 * gap + 2), 255)
        ImageDraw.Draw(rule).rectangle((0, gap, self.available - 1, gap + 1), fill=0)
        strips = [rule]

        def block(value, size, bold=False):
            strips.extend(self.line(items, size, bold) for items in self.wrap(value, size, bold))

        def pair(left, right, size, bold=False):
            a, b = list(clusters(left)), list(clusters(right))
            wa = self.measure(a, size, bold)[0]
            wb = self.measure(b, size, bold)[0]
            if wa + wb + 12 > self.available:
                block(left, size, bold)
                block(right, size, bold)
                return
            row = self.line(a, size, bold)
            if b:
                trailing = self.line(b, size, bold, True)
                row.paste(
                    trailing.crop((self.available - wb, 0, self.available, trailing.height)),
                    (self.available - wb, 0),
                )
            strips.append(row)

        pair(f"#{ticket.receipt_no:04d}", ticket.local_time, LAYOUT["header_px"], True)
        block(ticket.author_name, LAYOUT["author_px"], True)
        strips.append(rule)
        block(ticket.comment_text, LAYOUT["comment_px"])
        strips.append(rule)
        offset = ticket.video_offset
        stamp = "" if offset is None else f"{offset // 60}:{offset % 60:02d}"
        if ticket.stream_label or stamp:
            pair(ticket.stream_label, stamp, self.minimum)
        image = Image.new("L", (self.width, sum(s.height for s in strips) + gap), 255)
        y = 0
        for strip in strips:
            image.paste(strip, (self.margin, y))
            y += strip.height
        return image.point(lambda px: 255 if px >= LAYOUT["threshold"] else 0, mode="1")
