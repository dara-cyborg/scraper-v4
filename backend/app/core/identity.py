"""Comment identity operations for a single Database.write transaction."""

import hashlib
import unicodedata
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import Connection, text

from ..schemas import CommentIngest
from .clock import Clock, utc_iso


class IdentityError(ValueError):
    pass


def normalize(value: str) -> str:
    return " ".join(unicodedata.normalize("NFC", value).split())


def fingerprint(author_key: str, body: str) -> str:
    data = f"{author_key}|{normalize(body)}".encode()
    return hashlib.sha1(data, usedforsecurity=False).hexdigest()


@dataclass(frozen=True)
class Match:
    comment_id: int
    created: bool = False


@dataclass(frozen=True)
class Snapshot:
    matches: tuple[Match, ...]

    @property
    def inserted(self) -> int:
        return sum(item.created for item in self.matches)

    @property
    def known(self) -> int:
        return len(self.matches) - self.inserted


@dataclass(frozen=True)
class Candidate:
    id: int
    external_id: str | None
    flagged: bool


class Identity:
    def __init__(self, conn: Connection, clock: Clock):
        if not conn.in_transaction():
            raise RuntimeError("Identity requires a writer transaction")
        self.conn = conn
        self.clock = clock

    def _external(self, stream: str, external: str) -> int | None:
        value = self.conn.execute(
            text("""
            SELECT id FROM comments WHERE stream_id=:stream AND external_comment_id=:external
        """),
            {"stream": stream, "external": external},
        ).scalar_one_or_none()
        return int(value) if value is not None else None

    def _known(self, event: CommentIngest) -> int | None:
        stream = str(event.stream_id)
        row = self.conn.execute(
            text("""
            SELECT id, stream_id, external_comment_id FROM comments WHERE client_event_id=:event
        """),
            {"event": str(event.client_event_id)},
        ).one_or_none()
        external = event.external_comment_id
        if row is not None:
            if row.stream_id != stream or (
                external and row.external_comment_id not in (None, external)
            ):
                raise IdentityError("CLIENT_EVENT_CONFLICT")
            # Retry keys never authorize an identity change. Late IDs use adopt().
            return int(row.id)
        return self._external(stream, external) if external else None

    def adopt(self, stream: str, comment_id: int, external: str) -> Match:
        """Apply an explicit late permalink. A conflict keeps both rows visible."""
        if not external.isascii() or not external.isdigit():
            raise IdentityError("INVALID_EXTERNAL_ID")
        owner = self._external(stream, external)
        if owner == comment_id:
            return Match(comment_id)
        result = self.conn.execute(
            text("""
            UPDATE comments SET external_comment_id=:external, possible_duplicate_of=:owner
            WHERE id=:id AND stream_id=:stream AND external_comment_id IS NULL
        """),
            {
                "external": external if owner is None else None,
                "owner": owner,
                "id": comment_id,
                "stream": stream,
            },
        )
        if result.rowcount != 1:
            raise IdentityError("ADOPTION_CONFLICT")
        return Match(comment_id)

    def _candidates(self, event: CommentIngest) -> list[Candidate]:
        rows = self.conn.execute(
            text("""
            SELECT id, external_comment_id, possible_duplicate_of, text FROM comments
            WHERE stream_id=:stream AND fingerprint=:fp AND author_key=:author
            ORDER BY occurrence_index
        """),
            {
                "stream": str(event.stream_id),
                "fp": fingerprint(event.author_key, event.text),
                "author": event.author_key,
            },
        )
        body = normalize(event.text)
        return [
            Candidate(r.id, r.external_comment_id, r.possible_duplicate_of is not None)
            for r in rows
            if normalize(r.text) == body
        ]

    def _insert(self, event: CommentIngest, duplicate: int | None = None) -> Match:
        params = event.model_dump(mode="json", exclude={"selector_profile"})
        params.update(
            fp=fingerprint(event.author_key, event.text),
            duplicate=duplicate,
            posted_at=event.posted_at,
            captured_at=utc_iso(self.clock.now()),
        )
        value = self.conn.execute(
            text("""
            INSERT INTO comments (
              stream_id,session_id,seq,client_event_id,external_comment_id,fingerprint,
              occurrence_index,author_key,author_name,author_profile_url,parent_external_comment_id,
              text,text_lang,has_attachment,dm_state,capture_mode,possible_duplicate_of,
              posted_at_raw,posted_at,video_offset_sec,captured_at,schema_version
            ) VALUES (
              :stream_id,:session_id,
              (SELECT coalesce(max(seq),0)+1 FROM comments WHERE stream_id=:stream_id),
              :client_event_id,:external_comment_id,:fp,
              (SELECT coalesce(max(occurrence_index),0)+1 FROM comments
               WHERE stream_id=:stream_id AND fingerprint=:fp),
              :author_key,:author_name,:author_profile_url,:parent_external_comment_id,
              :text,:text_lang,:has_attachment,:dm_state,:capture_mode,:duplicate,
              :posted_at_raw,:posted_at,:video_offset_sec,:captured_at,:schema_version
            ) RETURNING id
        """),
            params,
        ).scalar_one()
        return Match(int(value), True)

    # TODO(B4): retain both paths until live permalink availability is confirmed.
    def ingest(self, event: CommentIngest) -> Match:
        known = self._known(event)
        if known is not None:
            return Match(known)
        if event.external_comment_id:
            orphans = [r for r in self._candidates(event) if not r.external_id and not r.flagged]
            if len(orphans) == 1:
                return self.adopt(str(event.stream_id), orphans[0].id, event.external_comment_id)
            if orphans:
                return self._insert(event, orphans[0].id)
        return self._insert(event)

    def snapshot(self, events: Sequence[CommentIngest]) -> Snapshot:
        if len({(e.stream_id, e.session_id) for e in events}) > 1:
            raise IdentityError("MIXED_SNAPSHOT")
        # Plan against the pre-insert multiset. Never consume an exact match twice.
        assigned: dict[int, int] = {}
        reserved: set[int] = set()
        groups: dict[tuple[str, str], list[int]] = defaultdict(list)
        duplicate: dict[int, int] = {}
        first_event: dict[UUID, int] = {}
        first_external: dict[str, int] = {}
        repeats: dict[int, int] = {}
        for i, event in enumerate(events):
            first = first_event.setdefault(event.client_event_id, i)
            if first != i:
                if events[first].external_comment_id != event.external_comment_id:
                    raise IdentityError("CLIENT_EVENT_CONFLICT")
                repeats[i] = first
                continue
            if event.external_comment_id:
                first = first_external.setdefault(event.external_comment_id, i)
                if first != i:
                    repeats[i] = first
                    continue
            known = self._known(event)
            if known is not None:
                assigned[i] = known
                reserved.add(known)
            else:
                groups[event.author_key, normalize(event.text)].append(i)

        for indices in groups.values():
            candidates = self._candidates(events[indices[0]])
            available = [r for r in candidates if r.id not in reserved]
            # Prefer an orphan for a fallback node before assigning a new permalink.
            available.sort(key=lambda r: r.external_id is not None)
            fallback = [i for i in indices if events[i].external_comment_id is None]
            for i, row in zip(fallback, available, strict=False):
                assigned[i] = row.id
            for i in fallback[len(available) :]:
                if candidates:
                    duplicate[i] = candidates[0].id
            orphans = [r for r in available[len(fallback) :] if not r.external_id and not r.flagged]
            exact = [i for i in indices if events[i].external_comment_id is not None]
            if orphans and exact:
                event = events[exact[0]]
                external = event.external_comment_id
                if len(orphans) == 1 and len(exact) == 1 and external is not None:
                    self.adopt(str(event.stream_id), orphans[0].id, external)
                    assigned[exact[0]] = orphans[0].id
                else:
                    for i in exact:
                        duplicate[i] = orphans[0].id

        matches: list[Match] = []
        for i, event in enumerate(events):
            if i in repeats:
                matches.append(Match(matches[repeats[i]].comment_id))
            elif i in assigned:
                matches.append(Match(assigned[i]))
            else:
                snapshot = event.model_copy(update={"capture_mode": "snapshot"})
                matches.append(self._insert(snapshot, duplicate.get(i)))
        return Snapshot(tuple(matches))
