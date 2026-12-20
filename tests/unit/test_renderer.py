import hashlib

import pytest
import regex

from app.printing.renderers.pillow_raqm import TicketRenderer, clusters, features, runs, strip_emoji
from app.printing.ticket import PrintTicket, sample_sheet

SAMPLE = PrintTicket(
    receipt_no=17,
    local_time="09:05",
    stream_label="Live 07",
    video_offset=2260,
    author_name="Buyer 17",
    comment_text="ខ្មែរ • 蓝色 XL #2 🛍️",
)


@pytest.mark.parametrize(
    ("ticket", "height", "digest"),
    [
        (sample_sheet(), 509, "ca5e546332f4fbdf052633ee3952849b1144025df9d06a3a693c6fb9d56f1727"),
        (SAMPLE, 223, "d2b242247d7d8122f3a9f9d9ccf97ba8e27fb5cc3a1d864d574d66d0b79c17eb"),
    ],
)
def test_golden_raster(ticket, height, digest):
    # Compare exact one-bit pixels independently of encoder metadata.
    image = TicketRenderer().render(ticket)
    assert image.mode == "1" and image.size == (384, height)
    assert hashlib.sha256(image.tobytes()).hexdigest() == digest


def test_khmer_shaping_gate():
    assert features.check("raqm"), "Missing Raqm/FriBidi: Khmer shaping cannot be verified"
    face = TicketRenderer().font("km", 32)
    for word in ("ខ្មែរ", "ស្ត្រី", "ក្រុម"):
        assert face.getlength(word) < 0.7 * sum(face.getlength(c) for c in word)
        assert face.getmask(word).getbbox()


def test_missing_shaper_fails_closed(monkeypatch):
    monkeypatch.setattr(features, "check", lambda name: False)
    with pytest.raises(RuntimeError, match="Raqm"):
        TicketRenderer()


def test_script_runs_and_emoji():
    assert strip_emoji("1️⃣#*42👩🏽‍💻🇰🇭🥰") == "1#*42"
    for joiner in ("\u200b", "\u200c", "\u200d"):
        assert strip_emoji("ក" + joiner + "中") == "ក" + joiner + "中"
        assert strip_emoji("🙂" + joiner + "ខ") == joiner + "ខ"
    assert list(runs(clusters("ABCខ្មែរ中文\U0010ffff"))) == [
        ("latin", "ABC"),
        ("km", "ខ្មែរ"),
        ("zh", "中文"),
    ]


@pytest.mark.parametrize("width", [128, 256, 384])
def test_grapheme_wrap(width):
    renderer = TicketRenderer(width)
    body = "ស្ត្រីក្រុមខ្មែរ中文a\u0301" * 7
    lines = list(renderer.wrap(body, 27))
    assert len(lines) > 1
    assert [g for line in lines for _, g in line] == regex.findall(r"\X", body)
    assert all(renderer.measure(line, 27)[0] <= renderer.available for line in lines)
    assert renderer.render(SAMPLE).width == width


def test_snapshot_fields():
    ticket = PrintTicket.from_payload(
        dict(
            printed=False,
            receipt_no=10,
            author_name="Buyer",
            text="Latest edit",
            stream_label="Evening",
            captured_at="2026-12-20T01:01:00Z",
        )
    )
    assert ticket.comment_text == "Latest edit" and ticket.copies == 1
    assert ticket.video_offset is None
    renderer = TicketRenderer()
    replay = ticket.model_copy(update={"video_offset": 0})
    assert renderer.render(ticket).tobytes() != renderer.render(replay).tobytes()
