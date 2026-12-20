from datetime import datetime
from typing import Annotated, Literal

from pydantic import UUID4, BaseModel, ConfigDict, Field, field_validator

from .core.clock import utc_iso


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    schema_version: Annotated[int, Field(strict=True, ge=1, le=1)]


NumericId = Annotated[str, Field(pattern=r"^[0-9]+$")]


class CommentIngest(Payload):
    client_event_id: UUID4
    stream_id: UUID4
    session_id: UUID4
    capture_mode: Literal["live", "snapshot"]
    external_comment_id: NumericId | None = None
    author_key: str = Field(pattern=r"^[a-zA-Z0-9._-]+$")
    author_name: str
    author_profile_url: str | None = None
    text: str
    text_lang: str | None = None
    has_attachment: bool = Field(strict=True)
    posted_at_raw: str | None = None
    video_offset_sec: int | None = Field(default=None, ge=0, strict=True)
    dm_state: Literal["available", "replied", "none"]
    parent_external_comment_id: NumericId | None = None
    selector_profile: str = Field(min_length=1)

    @field_validator("author_profile_url")
    @classmethod
    def canonical_profile(cls, value: str | None) -> str | None:
        import re

        if value is None:
            return None
        match = re.fullmatch(r"https://www\.facebook\.com/([a-zA-Z0-9._-]+)/?", value)
        if not match or match[1] in {".", "..", "profile.php"}:
            raise ValueError("Expected a canonical profile URL")
        return value.rstrip("/")

    @field_validator("posted_at_raw")
    @classmethod
    def normalize_spaces(cls, value: str | None) -> str | None:
        return value.replace("\u202f", " ") if value else value

    @property
    def posted_at(self) -> str | None:
        if not self.posted_at_raw:
            return None
        try:
            local = datetime.strptime(self.posted_at_raw, "%A, %B %d, %Y at %I:%M %p")
            return utc_iso(local.timestamp())
        except (ValueError, OverflowError, OSError):
            return None


class Error(BaseModel):
    code: str = Field(pattern=r"^[A-Z][A-Z0-9_]*$")
    message: str
    detail: dict[str, object] = Field(default_factory=dict)


class ErrorEnvelope(Payload):
    error: Error


class Attach(Payload):
    post_url: str
    previous_session_id: UUID4 | None = None
    tab_id: int = Field(strict=True, ge=0)
    extension_version: str = Field(min_length=1, max_length=64)
    selector_profile: str = Field(min_length=1, max_length=128)
    takeover: bool = Field(default=False, strict=True)

    @field_validator("post_url")
    @classmethod
    def canonical_video(cls, value: str) -> str:
        import re
        from urllib.parse import urlsplit

        url = urlsplit(value)
        parts = url.path.rstrip("/").split("/")
        if (
            url.scheme != "https"
            or url.netloc != "www.facebook.com"
            or len(parts) != 4
            or parts[2] != "videos"
            or not re.fullmatch(r"[A-Za-z0-9._-]+", parts[1])
            or parts[1] in (".", "..")
            or not re.fullmatch("[0-9]+", parts[3])
        ):
            raise ValueError("Invalid video URL")
        return url._replace(path="/".join(parts) + "/", query="", fragment="").geturl()

    @property
    def post_id(self) -> str:
        return self.post_url.split("/")[-2]


class Session(Payload):
    session_id: UUID4


class Heartbeat(Session):
    last_comment_seen_at: float | None = None
    visible_comment_nodes: int = Field(default=0, ge=0)
    selector_stats: dict[str, dict[NumericId, Annotated[int, Field(strict=True, ge=0)]]] = Field(
        default_factory=dict
    )
    external_id_rate: float | None = Field(default=None, ge=0, le=1)
    tab_state: str | None = None
    sort_newest: bool | None = Field(default=None, strict=True)  # TODO(B4): synthetic only


class Capture(CommentIngest):
    post_id: NumericId


class Batch(Payload):
    events: list[Capture] = Field(min_length=1, max_length=5000)


class SnapshotRequest(Session):
    post_id: NumericId
    events: list[Capture]


class CommentUpdate(Session):
    stream_id: UUID4
    post_id: NumericId
    comment_id: int = Field(strict=True, gt=0)
    external_comment_id: NumericId | None = None
    edited_text: str | None = None
    deleted: bool = Field(default=False, strict=True)
    dm_state: Literal["available", "replied", "none"] | None = None


class Trigger(Payload):
    do_print: bool = Field(strict=True)
    do_dm: bool = Field(strict=True)
    idempotency_key: str = Field(min_length=1, max_length=128)


class DMClaim(Session):
    stream_id: UUID4
    worker_id: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")


class Lease(Payload):
    lease_token: UUID4


class Checkpoint(Lease):
    stream_id: UUID4
    session_id: UUID4
    stage: Literal["about_to_send"]


class SendEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dialog_closed: bool = Field(strict=True)
    see_response: bool = Field(strict=True)


class Ack(Lease):
    outcome: Literal["failed_known", "sent_confirmed", "sent_unconfirmed"]
    error_code: (
        Literal[
            "DIALOG_TIMEOUT",
            "COMPOSER_TIMEOUT",
            "COMPOSER_MISMATCH",
            "NODE_NOT_READY",
            "TAB_BUSY",
            "REHYDRATE_TIMEOUT",
            "DM_UNAVAILABLE",
            "ALREADY_REPLIED",
            "COMMENT_NODE_GONE",
            "ID_MISMATCH",
            "DIALOG_MISMATCH",
            "SELECTOR_MISMATCH",
            "AMBIGUOUS_BUTTON",
            "BLOCKED_BY_PLATFORM",
            "SEND_FAILED",
        ]
        | None
    ) = None
    evidence: SendEvidence | None = None


class Resolve(Payload):
    decision: Literal["mark_sent", "mark_not_sent"]


class Login(Payload):
    token: str = Field(min_length=1, repr=False)


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    cancel_window_sec: float = Field(default=5, gt=0, le=3600)
    dm_expiry: float = Field(default=90, alias="action_expiry_sec.dm", gt=0, le=86400)
    print_expiry: float = Field(default=300, alias="action_expiry_sec.print", gt=0, le=86400)
    dm_template: str = Field(
        default="Hi {author_name}, thanks for your order! We'll confirm shortly.",
        min_length=1,
        max_length=2000,
    )
    dm_min_gap_sec: float = Field(default=8, ge=0, le=86400)
    dm_gap_jitter_sec: float = Field(default=4, ge=0, le=86400)
    dm_daily_cap: int = Field(default=200, ge=0)
    auto_pause_after_failures: int = Field(default=3, ge=1)
    dm_executor: Literal["extension"] = "extension"
    retention_days: int = Field(default=30, ge=0, le=36500)
    stall_warn_sec: int = Field(default=120, gt=0, le=86400)


class SettingsUpdate(Payload):
    settings: Preferences


class StreamLabel(Payload):
    label: str = Field(max_length=80)


class TemplatePreview(Payload):
    template: str = Field(max_length=2000)
