# Decisions log

## 2026-12-20 - Unknown printer progress (T13)

Only a confirmed zero-byte failure permits a retry under section 6.4.
Use null for bytes_sent when a blocking driver times out or fails during
submission without reporting progress. Assuming zero could cause a second
receipt. TCP and RAW counts reflect accepted bytes. GDI reports the submitted
one-bit raster size once drawing returns because it exposes no transport count.
Keep the per-printer lock until the driver call actually returns.

## 2026-12-20 - Browser dashboard access (T11)

Same-origin browser GETs can omit Origin. Rejecting every such request
would prevent loading the login page and reading the authenticated feed.
Allow only the static dashboard shell and its two assets before login.
For dashboard API reads without Origin require a valid cookie, same-origin
Fetch Metadata and the dashboard header. Keep loopback Host validation,
strict Origin checks for mutations and the WebSocket handshake, and the
explicit Origin requirement for token clients. Conversation navigation
stays disabled under the no-Facebook rule. The test sheet uses synthetic
text and HTML preview pending B1 and B5.

Record every deviation from `BLUEPRINT.md` here: date · what · why · alternative considered. Newest first.

## 2026-12-20 - Session continuity and capture scope (T06)

Section 5 requires reloads to resume the same stream and competing attaches
to fail. An optional previous_session_id lets the same tab rotate its own
session on the same video. Tab IDs alone can be reused. Other active-session
replacements require explicit takeover. Rule 15 limits the entire hub to
one active capture tab, including across different videos.

The section 7 example omits post_id. Keep the example parseable as a base
comment, but require the observed numeric post_id on HTTP capture requests
under section 5. Inferring it from the stream would hide navigation errors.

## 2026-12-20 - Ambiguous late IDs and mixed snapshots (T05)

Section 4.4 does not specify which orphan to adopt when several match.
Only adopt automatically when one unflagged candidate and one new ID
remain. Otherwise preserve a separate row with a possible_duplicate_of
reference. Picking the oldest match could target the wrong comment.
An explicit late-ID update can identify a specific orphan.

Reserve exact matches before comparing fallback counts. A stored row
cannot cover two different visible nodes. Use NFC and collapse whitespace
for comparison only, preserving original text, case and joiners. Occurrence
numbers start at one. Neither timestamp nor offset participates.

## 2026-12-20 - Claimed DM skips (T04)

Section 6.1 lists SKIPPED only from PENDING. Sections 6.3 and 6.4 require
ALREADY_REPLIED and DM_UNAVAILABLE to skip after claim. Allow CLAIMED to
SKIPPED only for a DM with the matching lease token, one of those codes and
no send checkpoint. Returning to PENDING first could allow a second claim.
Treating the result as FAILED would incorrectly signal a delivery failure.
