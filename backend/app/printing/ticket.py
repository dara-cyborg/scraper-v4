from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class PrintTicket(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    receipt_no: int = Field(ge=1)
    stream_label: str
    local_time: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    video_offset: int | None = Field(default=None, ge=0)
    author_name: str
    comment_text: str
    text_lang: str | None = None
    copies: int = Field(default=1, ge=1)

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> "PrintTicket":
        stamp = datetime.fromisoformat(payload["captured_at"])
        return cls(
            receipt_no=payload["receipt_no"],
            stream_label=payload.get("stream_label") or "",
            local_time=stamp.astimezone().strftime("%H:%M"),
            video_offset=payload.get("video_offset_sec"),
            author_name=payload["author_name"],
            comment_text=payload["text"]
            or ("[Attachment]" if payload.get("has_attachment") else ""),
            text_lang=payload.get("text_lang"),
            copies=payload.get("copies", 1),
        )


def sample_sheet() -> PrintTicket:
    # TODO(B1,B5): synthetic multilingual sheet pending anonymized examples and reader review.
    return PrintTicket(
        receipt_no=42,
        local_time="21:16",
        stream_label="58 mm · Test",
        author_name="សាកល្បង បោះពុម្ព",
        comment_text="កម្ពុជា ខ្មែរ សួស្តី\nស្ត្រី ក្រុម សៀវភៅ\nBlue shirt • អាវ • 蓝色衬衫\n"
        "0123456789   x2  #42 *\nLong line to verify wrapping on a narrow receipt printer.\n"
        "Emoji removed: 👩‍💻 Order 42 🎉",
    )
