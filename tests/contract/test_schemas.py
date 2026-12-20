from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.schemas import CommentIngest, ErrorEnvelope


@pytest.fixture
def sample():
    # TODO(B1): synthetic equivalent of the section 7 example.
    return dict(
        schema_version=1,
        client_event_id=str(uuid4()),
        stream_id=str(uuid4()),
        session_id=str(uuid4()),
        capture_mode="live",
        external_comment_id="10001",
        author_key="synthetic001",
        author_name="Buyer 001",
        author_profile_url="https://www.facebook.com/synthetic001",
        text="\u1780\u17b6",
        text_lang="km-KH",
        has_attachment=False,
        dm_state="available",
        parent_external_comment_id=None,
        selector_profile="fb-video-2026-12-a",
    )


@pytest.mark.parametrize(
    "extra",
    [
        {},
        dict(posted_at_raw=None, video_offset_sec=None),
        dict(posted_at_raw="Saturday, December 19, 2026 at 9:16\u202fPM", video_offset_sec=2260),
        dict(posted_at_raw="unparseable"),
    ],
)
def test_ingest(sample, extra):
    item = CommentIngest.model_validate(sample | extra)
    assert CommentIngest.model_validate_json(item.model_dump_json()) == item
    if item.video_offset_sec:
        assert item.posted_at.endswith("Z")
        assert item.posted_at_raw.endswith("9:16 PM")
    else:
        assert item.posted_at is None


@pytest.mark.parametrize(
    "changes",
    [
        {"schema_version": 2},
        {"schema_version": True},
        {"external_comment_id": "bad"},
        {"author_profile_url": "https://www.facebook.com/synthetic001?tracking=1"},
        {"raw_href": "invalid"},
    ],
)
def test_invalid(sample, changes):
    with pytest.raises(ValidationError):
        CommentIngest.model_validate(sample | changes)


def test_missing_version(sample):
    del sample["schema_version"]
    with pytest.raises(ValidationError):
        CommentIngest.model_validate(sample)


def test_error():
    item = ErrorEnvelope(schema_version=1, error={"code": "PAUSED", "message": "Paused"})
    assert ErrorEnvelope.model_validate_json(item.model_dump_json()) == item
