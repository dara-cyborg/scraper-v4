# Comment-to-Print & DM Hub — Final Blueprint (v7, ready for implementation)

**Status:** Final design, **ready for implementation**. Implementers start at `AGENTS.md` and `docs/TASKS.md`. Closed technical decisions and the operator-blocked inputs are in **§18**. **Phase 0 (live feasibility spike) is run by the operator, not by the implementer**: all code that does not need live Facebook or the real printer is built first, and the DM path ships disabled (`dm_enabled=false`, Rule 27) until Phase 0 signs off (§11). Capture selectors come from the operator's DOM sample; the DM flow (§0.3, §6.3) comes from the screen recording; the dialog's exact DOM and failure signal are still pending (§0.4, §18.2). v7 = v5 + recording review (§0.3 steps 2a–2b, §6.3 ④, §8.3 step 6, Rules 26–27) + §18.
**Context:** single operator · own Facebook Page (admin view) · Windows PC · local-first · one Chrome/Edge tab, one stream at a time
**Primary DM path:** browser extension (MV3) driving the native **Send message** button and its in-page private-reply dialog · **Fallback:** Meta Messenger Platform executor (§12)
**Print target:** 58 mm thermal, rasterized, Khmer / English / Chinese, no emoji
**Date:** 2026-12-20

---

## 0. What Your DOM Sample Proved (and What It Changed)

The sample is one comment on a Page **video** (`/{page}/videos/{video_id}/`) viewed as a Page admin, English UI, Khmer content.

### 0.1 Findings → design impact
| # | Evidence in the sample | Impact on the design |
| :--- | :--- | :--- |
| 1 | The comment root is `div[role="article"]` with `aria-label="Comment by {name} {age}"`. | Clean primary node selector. The aria prefix is English-only, so there is also a locale-independent fallback (§8.5). |
| 2 | **Numeric comment ID is in the DOM.** The timestamp link has `?comment_id=2288340568390182` and `/videos/1234036212911179/`. The avatar and name links carry the same ID base64-encoded (`comment:{video_id}_{comment_id}`). | **Exact identity.** Dedup and reload safety become exact for normal comments. The fingerprint machinery in v3 is demoted to a fallback (§4). |
| 3 | The comment sits inside `div[data-virtualized="false"]`. | **Virtualization is real.** Comments scrolled far away are likely unloaded. The wrapper, not the article, should carry our stamp, and the DM worker must scroll the comment back into view before acting (§8.3). |
| 4 | Every class is obfuscated (`x1g0dm76…`). | **Never select by class.** Use role, aria, href, `dir`, `lang`, `data-*`, and exact text only. |
| 5 | **Send message** is `div[role="button"]` with plain text, inside `li[role="presentation"]`. It sits beside Like, React, Downvote, Reply, **Hide**, and a "Delete, hide or report" menu. | The DM click must be an **exact-text, scoped, exactly-one-match** click with a never-click list (§8.3). Mis-clicking **Hide** or the report menu is a real hazard. |
| 6 | Links contain session tracking tokens (`__cft__[0]`, `__tn__`). Avatar URLs are signed and expiring. | Strip all query params except `comment_id`. Never store raw hrefs or avatar URLs. |
| 7 | A bold button shows **`37:40`** (video offset). It appears on comments seen on a **replay**; per the operator, **comments from a currently running live do not carry it**. A hidden tooltip also holds an absolute time. | **Never a detection or identity signal.** Both are *optional, informational* fields (`video_offset_sec`, `posted_at_raw`): never required to recognize a comment, never part of the fingerprint, never waited for by the observer, and a missing value is normal, not an error. |
| 8 | The text span has `lang="km-KH"`. Both the name and the text are Khmer. | Khmer is the **primary** language, not an edge case. The shaping gate (§9) is critical. `text_lang` is a font hint. These strings become the printer test sheet. |
| 9 | The page URL contains the video ID. | `streams.post_id` is derived from the URL. The stream guard can detect SPA navigation to a different video (§5). |
| 10 | A `Follow back` button and the avatar link sit in the same header. | Name extraction must target the specific name anchor (§8.5), not "any link or button in the header." |

### 0.2 Verified extraction from fixture 001
| Field | Value extracted from your sample |
| :--- | :--- |
| `external_comment_id` | `2288340568390182` |
| `post_id` (video) | `1234036212911179` |
| `author_key` | `e9dwlz4byc` (profile path segment) |
| `author_name` | `ម៉ាក់ សៀវមុី` |
| `text` / `text_lang` | `សុំមេីលខោវអូន` / `km-KH` |
| `posted_at_raw` *(optional)* | `Saturday, December 19, 2026 at 9:16 PM` (local, minute resolution) |
| `video_offset_sec` *(optional)* | `2260` (`37:40`); absent on live comments |
| `dm_state` | `available` (exactly one **Send message** button) |

Copy the uploaded element into `tests/fixtures/001_video_comment_with_send_message.html` as the first fixture. **Anonymize the buyer's name before committing it to any repo** (keep the Khmer script and structure; change the name and handle).

### 0.3 What the screen recording proved (`sendmessage.mp4`)
Recorded on a **currently live** video, viewed as the Page, comment sort **Newest**, compact sidebar layout.

| Step | What happens on screen |
| :--- | :--- |
| 1 | The operator clicks the comment's blue **Send message** link in its action row (next to Reply and Hide). |
| 2a | **Before the dialog's content appears, a loading skeleton is shown for about 1 s** (the same modal frame with only a close (X) button and grey shimmer bars, no title, no preview, no box). The modal then fills in and **shifts position** (it re-centers higher on the screen). | 
| 2b | Once loaded, the **in-page modal dialog** shows (no new tab, popup, or iframe visible). Title **"Message {buyer name}"**, text *"Start a conversation only the two of you can see. Send a private reply to {name}'s comment in Messenger."*, a **preview of the comment** (name, text, "a few seconds ago"), a text box with placeholder **"Send a message as {Page name}"**, a **Go back to comment** link, a disabled **Send message** button, and a close (X) button. |
| 3 | Typing into the box **enables** the dialog's Send message button (solid blue with a Messenger icon). |
| 4 | Clicking it turns the button into a disabled **"Sending…"** for roughly **3–4 seconds**. |
| 5 | The dialog **closes by itself**, and in the comment's action row **"Send message" is replaced by "See response"** (grey). |
| 6 | Other comments are unchanged (still "Send message"). The Page's own pinned comment shows only Reply / Unpin (no Send message). |

**Design consequences**
- **This is Meta's *private reply* UI.** It allows one private reply per comment, and the comment's own button records that it happened. `See response` is both the **success signal** and a permanent **"already replied"** state. The app tracks it as `dm_state` (`available` / `replied` / `none`) and uses it to prevent duplicates, to reconcile `UNKNOWN` outcomes automatically, and to show badges (§6.3).
- **Two "Send message" buttons exist while the dialog is open** (the comment's, and the dialog's). Every click is scoped: the comment's button to its article, the send button to the dialog only (§8.3).
- **The dialog has a loading state.** The modal container exists before its content does, so "dialog found" is not "dialog ready". Identity checks and the composer lookup must wait for the ready state (title, preview and box all present). Verifying against the skeleton would produce a false `DIALOG_MISMATCH`, and the layout shift means click coordinates and bounding boxes taken before ready are stale (§6.3 ④, §8.3 step 6).
- **The dialog lets the app verify the recipient before sending**: its title carries the buyer's name and it previews the comment text. The worker compares both to the claimed comment before the checkpoint.
- **The dialog is in the same document**, so one content script covers the whole flow (to be confirmed against its DOM in Phase 0).
- The compact sidebar layout differs from the layout in fixture 001. Selectors are structural, so they should hold, but **both layouts must pass the self-test**.
- Comment sort must be **Newest** (the operator's responsibility; a health warning is planned, §8.4).
- A few comments in the recording show a bold number next to their age (for example `0:05`, `1:56:37`). It can therefore appear on live comments too, so it stays strictly optional either way.

### 0.4 Still unknown (resolved in Phase 0, not guessed)
1. The **DOM of the dialog**: roles/aria, whether the box is a `textarea` or a rich-text editor, how the disabled Send button is marked, and how to type Khmer into it reliably.
2. The **failure signal**: what the dialog shows when a send fails (reply window passed, network error, platform block).
2a. The **ready signal** for the dialog: what distinguishes the skeleton from the loaded dialog in the DOM (for example the presence of the title element or the composer), and how long loading takes on a slow connection.
3. The **reply window**: how old a comment can be before the button disappears or changes.
4. Whether **currently live** comments carry the permalink link (`comment_id`) as the replay sample did. If they don't, tier 2 (§4.2) becomes the primary path for lives, and the design already supports that.
5. The structure of a **reply**, a comment **showing See response**, and a comment with emoji, mention, link, or sticker.
6. Whether the `data-virtualized` wrapper persists when unloaded and `scrollIntoView` rehydrates it.
7. What happens with comment sort **Most relevant**.
8. Printer model, driver, width, cutter, and the operator's receipt layout.

---

## 1. Principles and Guarantees

### 1.1 Guarantees
| # | Guarantee | Meaning |
| :--- | :--- | :--- |
| G1 | **No silent comment loss** | Every observed comment is stored. When identity is uncertain, keep a *visible, flagged* duplicate. Never drop silently. |
| G2 | **Operator-initiated only** | No auto mode. Nothing prints or DMs unless the operator clicks. |
| G3 | **5-second cancel window** | Every action is cancellable until it actually starts, including after the timer if unclaimed. |
| G4 | **DMs are at-most-once** | Never auto-retried after the extension records `about_to_send`. Uncertain outcomes become `UNKNOWN`. The comment's own button state (`See response`) reconciles them automatically when it proves the DM went out; otherwise a human decides. |
| G5 | **Stale work never fires** | Every action expires. After a restart, pause, or disconnect, the operator gets a fresh cancel window or the action expires with an alert. |
| G6 | **Failures are loud and persistent** | Every terminal failure persists an alert and offers manual retry. |
| G7 | **Pause blocks new work, never reporting** | In-flight work reaches a safe point and can still report. |
| G8 | **The extension can only click what it can prove** | A DM click happens only on an element that is inside the target comment, matches the exact allowlisted text, and is the only match (§8.3). |

### 1.2 Honest limits
- Facebook DOM automation of a Page inbox is outside Meta's intended use. The operator accepts account risk (mitigations §6.6, §12).
- Selectors are fragile by nature. The design detects drift fast (§8.4) rather than pretending it won't happen.
- If a comment's permalink link is missing (fallback path), a reload can produce a *visible, flagged* duplicate. With the permalink present, dedup is exact.
- Each comment can receive **one** private reply through this UI. Once sent, its button reads `See response` and a second DM to that comment is not possible from the app. A buyer's *other* comments are separate.

### 1.3 Non-goals (deferred on purpose)
Multi-operator · multiple tabs or streams · macOS/Linux · VPN/remote mode · billing/licensing · order parsing / inventory · auto-reply or auto-print · Firefox · mobile · translating comments. (VPN, Graph executor, and billing are optional Phase 7.)

---

## 2. Architecture

```text
┌──────────────────────── Chrome / Edge ────────────────────────┐
│ Facebook video page                                            │
│   observer.js   (capture, snapshot, wrapper stamping)          │
│   dm_worker.js  (scroll-to, preflight, click, fill, confirm)   │
│        │  chrome.runtime messages only                         │
│ background.js (MV3 service worker)                             │
│   leader election · WS + heartbeat · offline buffer · api      │
└────────┬───────────────────────────────────────────────────────┘
         │ HTTP + WS on 127.0.0.1  (X-Hub-Token / WS first-message auth)
┌────────▼──────────── Hub (FastAPI, ONE uvicorn worker) ─────────┐
│ api/v1 · auth · repositories (SQLite WAL, CAS transitions)      │
│ core: scheduler · reaper · job_state · pacing · event_bus       │
│ executors/dm: extension (pull) · graph_api (optional, push)     │
│ printing: ticket → renderer (1-bit raster) → adapter            │
│ web/ dashboard (served by hub, cookie login)                    │
└────────┬────────────────────────────────────────────────────────┘
         ▼
 Windows queue (RAW ESC/POS or GDI) · TCP 9100 · HTML preview
```

### Boundaries (non-negotiable)
- **Selectors are data** (`extension/selectors.json`), never in code, backend, or UI. **Never use CSS class names.**
- **Content scripts never call the hub.** Everything goes through `background.js`.
- **No API route has side effects.** Routes create jobs; the scheduler and workers execute them.
- **State transitions only through `job_state.py`**, using compare-and-set SQL with job recompute in the same transaction.
- **Adapters are dumb.** Printer adapters receive a raster and return a result.
- **One uvicorn worker.** The scheduler is a single asyncio task. State this in the README.

---

## 3. Data Model (SQLite, WAL, Alembic migrations from day one)

```sql
PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON; PRAGMA busy_timeout=5000;

CREATE TABLE streams (
  id TEXT PRIMARY KEY,                    -- uuid
  source TEXT NOT NULL DEFAULT 'facebook',
  post_url TEXT NOT NULL,                 -- canonical: https://www.facebook.com/{page}/videos/{id}/ (no query)
  post_id TEXT NOT NULL,                  -- video id from the URL
  label TEXT,                             -- operator-entered live name (optional, printed on tickets)
  status TEXT NOT NULL,                   -- ACTIVE | ENDED
  active_session_id TEXT,                 -- the ONE session allowed to capture & claim
  last_heartbeat_at REAL,
  started_at TEXT NOT NULL, ended_at TEXT
);

CREATE TABLE capture_sessions (           -- one per page load / attach
  id TEXT PRIMARY KEY,
  stream_id TEXT NOT NULL REFERENCES streams(id),
  tab_id INTEGER, extension_version TEXT, selector_profile TEXT,
  started_at TEXT NOT NULL, ended_at TEXT, end_reason TEXT
);

CREATE TABLE comments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  stream_id TEXT NOT NULL REFERENCES streams(id),
  session_id TEXT NOT NULL REFERENCES capture_sessions(id),
  source TEXT NOT NULL DEFAULT 'facebook',
  seq INTEGER NOT NULL,                   -- per-stream ordinal; printed as the receipt number
  client_event_id TEXT NOT NULL UNIQUE,   -- retry/replay idempotency (uuid minted by the extension)
  external_comment_id TEXT,               -- numeric Facebook comment id (tier 1); NULL only on fallback path
  fingerprint TEXT NOT NULL,              -- sha1(author_key | normalized_text) ONLY; offset/time deliberately excluded
  occurrence_index INTEGER NOT NULL,      -- n-th row with this fingerprint in the stream (hub-assigned)
  author_name TEXT NOT NULL,
  author_key TEXT NOT NULL,               -- profile path segment, or ?id= for profile.php links
  author_profile_url TEXT,                -- canonical, query stripped
  parent_external_comment_id TEXT,        -- set for replies
  text TEXT NOT NULL,                     -- '' allowed (attachment-only comments)
  text_lang TEXT,                         -- e.g. 'km-KH' (renderer font hint)
  has_attachment INTEGER NOT NULL DEFAULT 0,
  edited_text TEXT, deleted_at TEXT,
  dm_state TEXT NOT NULL DEFAULT 'none',  -- 'available' (button "Send message") | 'replied' ("See response") | 'none'; re-checked at preflight
  capture_mode TEXT NOT NULL,             -- 'live' | 'snapshot'
  possible_duplicate_of INTEGER REFERENCES comments(id),
  posted_at_raw TEXT, posted_at TEXT,     -- OPTIONAL: raw tooltip text; hub-parsed ISO; NULL when absent
  video_offset_sec INTEGER,               -- OPTIONAL: from the bold "37:40" button; NULL when absent (e.g. live comments)
  captured_at TEXT NOT NULL,
  schema_version INTEGER NOT NULL DEFAULT 1,
  UNIQUE(stream_id, fingerprint, occurrence_index),
  UNIQUE(stream_id, seq)
);
CREATE UNIQUE INDEX ux_comments_ext ON comments(stream_id, external_comment_id)
  WHERE external_comment_id IS NOT NULL;
CREATE VIRTUAL TABLE comments_fts USING fts5(text, author_name, content='comments', content_rowid='id');
-- (+ triggers keeping comments_fts in sync)

CREATE TABLE jobs (
  id TEXT PRIMARY KEY,
  comment_id INTEGER NOT NULL REFERENCES comments(id),
  stream_id TEXT NOT NULL REFERENCES streams(id),
  idempotency_key TEXT NOT NULL UNIQUE,
  status TEXT NOT NULL,                   -- QUEUED|RUNNING|DONE|PARTIAL|UNKNOWN|FAILED|CANCELLED
  run_at REAL NOT NULL,                   -- unix seconds, server clock
  cancel_window_sec REAL NOT NULL,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);

CREATE TABLE job_actions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id TEXT NOT NULL REFERENCES jobs(id),
  comment_id INTEGER NOT NULL,            -- denormalized for the active-action guard
  stream_id TEXT NOT NULL,
  action_type TEXT NOT NULL,              -- 'print' | 'dm'
  status TEXT NOT NULL,                   -- PENDING|CLAIMED|DONE|FAILED|UNKNOWN|CANCELLED|EXPIRED|SKIPPED
  attempts INTEGER NOT NULL DEFAULT 0,
  max_attempts INTEGER NOT NULL,          -- total attempts: dm 3 · print 2
  next_attempt_at REAL NOT NULL DEFAULT 0,
  expires_at REAL NOT NULL,               -- run_at + action_expiry_sec
  lease_token TEXT, lease_expires_at REAL, worker_id TEXT,
  checkpoint TEXT,                        -- NULL | 'about_to_send'
  error_code TEXT, error_detail TEXT,
  payload_json TEXT NOT NULL,             -- snapshot: rendered DM text OR ticket data + printer config
  resolved_by TEXT,                       -- 'operator' when settled manually
  started_at REAL, finished_at REAL,
  UNIQUE(job_id, action_type)
);
CREATE UNIQUE INDEX ux_active_action ON job_actions(comment_id, action_type)
  WHERE status IN ('PENDING','CLAIMED');   -- blocks double-clicks even with different keys

CREATE TABLE printers (
  id TEXT PRIMARY KEY, name TEXT NOT NULL,
  kind TEXT NOT NULL,                     -- 'windows_raw' | 'windows_gdi' | 'tcp' | 'html'
  config_json TEXT NOT NULL,              -- queue / host:port / width_px / feed / cut
  is_default INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE settings (key TEXT PRIMARY KEY, value_json TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE alerts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  severity TEXT NOT NULL, code TEXT NOT NULL, message TEXT NOT NULL,
  stream_id TEXT, comment_id INTEGER, action_id INTEGER,
  dedupe_key TEXT, count INTEGER NOT NULL DEFAULT 1,
  acknowledged INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL, last_seen_at TEXT NOT NULL
);
CREATE TABLE audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, actor TEXT NOT NULL,
  event TEXT NOT NULL, ref TEXT, detail_json TEXT
);
```

### Settings keys and defaults
| Key | Default | Notes |
| :--- | :--- | :--- |
| `global_pause` / `paused_at` | `false` | Persisted; survives restart. |
| `cancel_window_sec` | `5` | Snapshotted into each job. |
| `action_expiry_sec.dm` / `.print` | `90` / `300` | Counted from `run_at`; extended by paused time. |
| `dm_template` | `"Hi {author_name}, thanks for your order! We'll confirm shortly."` | `{comment_text}` is available but off by default. |
| `dm_min_gap_sec` / `dm_gap_jitter_sec` | `8` / `4` | Randomized delay between DM executions. |
| `dm_daily_cap` | `200` | Per local calendar day. |
| `auto_pause_after_failures` | `3` | Consecutive DM `FAILED`/`UNKNOWN`. |
| `dm_executor` | `extension` | or `graph_api`. |
| `retention_days` | `30` | Daily purge; `0` keeps forever. |
| `stall_warn_sec` | `120` | Capture-stall banner threshold. |

---

## 4. Comment Identity, Dedup, and Reload Safety

### 4.1 Tier 1: external comment ID (the normal path)
Your DOM exposes the numeric comment ID, so identity is **exact**:
- `external_comment_id` = `comment_id` query param of the timestamp link when it is all digits; otherwise decode the base64 `comment_id` on the name/avatar link (`comment:{post}_{comment}`).
- Unique per stream (partial unique index). A second observation of the same ID is **never** a new row.
- **Phase 0 must confirm that currently live comments carry this link** (the sample came from a replay). If they don't, tier 2 below is the primary path for lives.
- This is what makes reload safe: a snapshot of 80 visible comments after a reload inserts only the IDs the hub hasn't seen.

### 4.2 Tier 2: fallback fingerprint (only if the permalink link is missing)
- `fingerprint = sha1(author_key | normalize(text))`. The **video offset and the absolute time are deliberately excluded**: they may be absent on live comments or render later, so including them would make the same comment fingerprint differently before and after a reload. Repeated identical comments from one buyer are separated by `occurrence_index` and the multiset reconciliation below.
- The hub assigns `occurrence_index` in the insert transaction. `(stream_id, fingerprint, occurrence_index)` is unique **by construction**. It counts, it never rejects.
- Reload reconciliation for tier-2 nodes is a **multiset** compare: per fingerprint, `visible` vs `stored`; insert only `visible − stored` rows (the last occurrences in DOM order), flagged `capture_mode='snapshot'` and `possible_duplicate_of` where ambiguous.

### 4.3 Live path
1. The observer waits for a new node to **settle**: up to 1.5 s, polling every 100 ms, for the permalink link (the part most likely to render late). It **never waits for, or requires, the video offset or time tooltip.** It then emits one event.
2. `POST /events/comments {client_event_id, …}`. The hub returns: `200` + the stored row if `client_event_id` or `external_comment_id` is already known (idempotent replay); `201` for a new row.
3. If the permalink never appears within the settle window, the observer emits a tier-2 event and later sends `comments:update {comment_id, external_comment_id}` when the link renders.

### 4.4 ID adoption (upgrading a tier-2 row)
When a tier-1 event arrives and no row has that ID, the hub first looks for an **orphan**: a row in the same stream with `external_comment_id IS NULL` and the same fingerprint inputs. If found, it adopts the ID onto that row instead of inserting a duplicate. If the ID already exists on another row, the orphan is flagged `possible_duplicate_of`.

### 4.5 Attach / reload
On every page load the observer sends an **ordered snapshot** of all currently rendered comments to `POST /streams/{id}/snapshot`. The hub inserts unknown IDs (tier 1), reconciles tier-2 by multiset, and returns counts. Comments that appeared while the extension was offline and are still on screen are recovered as `capture_mode='snapshot'` (distinct badge, still actionable). Comments that scrolled out of the DOM during an outage are lost to capture. The health banner (§8.4) makes the outage visible.

### 4.6 Edits and deletes
A known comment whose text changed → `comments:update`; the hub stores `edited_text` (original is immutable) and print/DM use the latest text, marked "(edited)" in the UI. A comment gone from the page gets `deleted_at` but stays actionable from the archive.

### 4.7 Replies
Assumed `aria-label="Reply by …"` and a nested article (**unverified; Phase 0**). A reply's `parent_external_comment_id` comes from the nearest ancestor comment article. Replies are captured, shown indented, and actionable like any comment.

---

## 5. Streams, Sessions, and Single-Tab Enforcement

- **Stream** = one monitored video, identified by the canonical URL `https://www.facebook.com/{page}/videos/{video_id}/` (query/hash stripped). The operator clicks **Start monitoring** (the extension offers it on matching URLs). A reload resumes the same stream.
- **Capture session** = one page load within a stream. `POST /streams:attach {post_url, tab_id, extension_version, selector_profile, takeover}` returns `{stream_id, session_id}`.
- **Leader election (hub-side):** one `active_session_id` per stream. A second attach gets `409 STREAM_ACTIVE_ELSEWHERE` unless `takeover=true`. `background.js` mirrors this; inactive tabs show a badge and do nothing.
- **SPA navigation guard:** Facebook navigates without reloading. `background.js` listens to `webNavigation.onHistoryStateUpdated`; if the canonical video ID changes, it **ends the stream and prompts the operator** (never silently attaches to a different video). Every captured comment's `post_id` must equal the stream's `post_id`, otherwise raise `STREAM_MISMATCH`.
- **Claims are scoped by `stream_id` + active session**, so a reload never orphans queued DMs. Actions for a stream that truly ended expire (G5).

---

## 6. Jobs, Actions, and the State Machine

### 6.1 States
```text
Job:     QUEUED → RUNNING → DONE | PARTIAL | UNKNOWN | FAILED | CANCELLED
Action:  PENDING → CLAIMED → DONE | FAILED | UNKNOWN
         PENDING → CANCELLED | EXPIRED | SKIPPED
         CLAIMED → PENDING        (release / pre-checkpoint lease loss / retry with backoff)
```

### 6.2 Rules
1. **Trigger** `POST /comments/{id}/trigger {do_print, do_dm, idempotency_key}` creates one job and 1–2 actions: `run_at = now + cancel_window_sec`, `expires_at = run_at + action_expiry`. The **rendered DM text** is built now, stored in `payload_json`, and returned for the preview toast. An existing active action of that type for the comment → `409 ACTIVE_ACTION_EXISTS` (the partial unique index enforces it). A deliberate reprint works once the earlier action is terminal.
2. **Idempotency key** is minted by the dashboard **per intent**: when the button renders, reused until the response arrives or the button disables.
3. **Start job** (scheduler, every 200 ms), one atomic statement including the pause predicate:
   ```sql
   UPDATE jobs SET status='RUNNING', updated_at=:now
   WHERE id=:id AND status='QUEUED' AND run_at <= :now_ts
     AND NOT EXISTS (SELECT 1 FROM settings WHERE key='global_pause' AND value_json='true');
   ```
   Actions are runnable only when `job.status='RUNNING'`, `action.status='PENDING'`, `now >= next_attempt_at`, and `now < expires_at`.
4. **Cancel job** (`POST /jobs/{id}/cancel`): one transaction: `UPDATE job_actions SET status='CANCELLED' WHERE job_id=:id AND status='PENDING'`, then recompute the job. The response lists actions that could **not** be cancelled (already `CLAIMED`). A single action can be cancelled via `/actions/{id}/cancel` while `PENDING`.
5. **Recompute** the job status inside every action transition's transaction (never lazily).
6. **Aggregation** (ignoring `CANCELLED` actions; `EXPIRED`/`SKIPPED` count as non-success):

   | Order | Condition | Job status |
   | :--- | :--- | :--- |
   | 1 | No remaining actions | `CANCELLED` |
   | 2 | Any `PENDING`/`CLAIMED` | `RUNNING` (`QUEUED` before start) |
   | 3 | All `DONE` | `DONE` |
   | 4 | Some `DONE`, others `FAILED`/`UNKNOWN`/`EXPIRED`/`SKIPPED` | `PARTIAL` |
   | 5 | None `DONE`, any `UNKNOWN` | `UNKNOWN` (needs review) |
   | 6 | None `DONE`, otherwise | `FAILED` |

   Print and DM are **independent**: a skipped or failed DM never blocks the print, and vice versa.

### 6.3 DM action protocol (extension executor), matched to the recorded flow

**UI flow (from the recording):** the comment's **Send message** → in-page dialog *"Message {name}"* (private reply, with a preview of the comment) → type in the box → the dialog's **Send message** enables → click → **Sending…** for ~3–4 s → the dialog closes by itself → the comment's button now reads **See response**.

```text
worker ─ POST /dm/claim {stream_id, session_id, worker_id}
       ◄ {action_id, lease_token, external_comment_id, author_name, comment_text, rendered_text, lease_expires_at}   (or 204)
  ① locate wrapper (data-hub-id), rehydrate, verify the article's id == claimed id           (§8.3 steps 1–3)
  ② read dm_state of THIS article:
       available → continue · replied → SKIPPED(ALREADY_REPLIED) · none → SKIPPED(DM_UNAVAILABLE)
  ③ click the article's "Send message"  (exact text, scoped to the article)
  ④ wait ≤ 8 s for the private-reply dialog to be READY: container present AND title, preview and box all rendered
     (the skeleton state does not count; ~1 s normally)                        → else close via X, DIALOG_TIMEOUT (retryable)
  ⑤ verify dialog identity: title name == author_name AND preview text matches comment_text
                                                                              → else close via X, FAILED(DIALOG_MISMATCH)
  ⑥ fill the dialog's box; wait ≤ 3 s for the dialog's Send to enable; read the box back and compare to rendered_text
     (renew lease every ~15 s: POST /actions/{id}/renew)                      → else close via X, COMPOSER_TIMEOUT / COMPOSER_MISMATCH (retryable)
  ⑦ POST /actions/{id}/checkpoint {lease_token, stage:'about_to_send'}
       ◄ ok         ── if this call fails or returns 409 (paused / lease lost): close the dialog via X, DO NOT CLICK SEND
  ⑧ click the DIALOG's "Send message"  (scoped to the dialog; never the identical button in the comment behind it)
  ⑨ watch ≤ 15 s:  "Sending…" → dialog closes → the article's button reads "See response"
  ⑩ POST /actions/{id}/ack {lease_token, outcome, error_code?, evidence?}
```

| `ack.outcome` | Condition | Hub result |
| :--- | :--- | :--- |
| `sent_confirmed` | **Dialog closed AND the article's button reads `See response`** (the success signal) | `DONE` |
| `failed_known` | Failure before Send, or the failure signal after Sending (dialog stays open showing an error, or Send re-enables and no flip happens) | `FAILED` (retry rules §6.4) |
| `sent_unconfirmed` | Send was clicked but neither signal is clear within 15 s (e.g. the dialog closed but the button hasn't flipped yet) | `UNKNOWN` |

- **Lease:** 45 s, renewed every ~15 s, hard cap 120 s per attempt. A normal DM takes roughly 10–20 s of UI time.
- **Reaper** on lease expiry: *before* checkpoint → `PENDING` (attempt counted, backoff) or `FAILED` if attempts are exhausted. *After* checkpoint → `UNKNOWN`, **never auto-retried**.
- **Late ack:** accepted only if the action is `UNKNOWN` and the token matches the last lease → reconciled to `DONE`/`FAILED`, flagged `reconciled`. Otherwise `409 LEASE_LOST` and the worker aborts.
- **`release`** (safe abort before checkpoint: paused, tab busy) returns the action to `PENDING` without consuming an attempt. The worker always closes any dialog it opened.
- **Platform evidence reconciles `UNKNOWN`.** The observer reports `dm_state` changes (`comments:update`). If an `UNKNOWN` DM's comment becomes `replied`, the hub sets the action to `DONE` (`resolved_by='evidence:see_response'`), logs it, and clears the alert. If the comment still reads `available` once the action has expired, the DM was almost certainly not sent: the dashboard says so and offers **Retry**. Facebook's one-private-reply-per-comment rule makes a duplicate unlikely, but the Retry button is still enabled only after a **fresh `dm_state` check** (`preflight.request`) shows `available`.
- **Manual resolve** (`POST /actions/{id}/resolve`, for `UNKNOWN` that evidence can't settle): `mark_sent` → `DONE` (`resolved_by='operator'`); `mark_not_sent` → `FAILED(OPERATOR_CONFIRMED_NOT_SENT)`, and the UI offers **Retry** (a normal trigger with a fresh window). Both write `audit_log`.

### 6.4 Retry policy
| Error code | Retry? | Notes |
| :--- | :--- | :--- |
| `DIALOG_TIMEOUT`, `COMPOSER_TIMEOUT`, `COMPOSER_MISMATCH`, `NODE_NOT_READY`, `TAB_BUSY`, `REHYDRATE_TIMEOUT` | Yes, up to 3 total attempts | Backoff 5 s then 15 s; the retry goes behind other work. Any dialog left open is closed first. |
| `DM_UNAVAILABLE` (no button), `ALREADY_REPLIED` (button reads `See response`) | No → `SKIPPED` | Dashboard disables the DM button when known (§10). |
| `COMMENT_NODE_GONE`, `ID_MISMATCH`, `DIALOG_MISMATCH`, `SELECTOR_MISMATCH`, `AMBIGUOUS_BUTTON` | No → `FAILED` | Alert; selector problems also raise a health alert. `DIALOG_MISMATCH` means the dialog was for a different person or comment: closed without sending. |
| `BLOCKED_BY_PLATFORM` (warning/challenge dialog) | No → `FAILED` | **Auto-pause** + alert. |
| After 3 failed attempts | Stop retrying → `FAILED` | Alert + manual **Retry**. "Drop" is never silent. |

**Print:** `max_attempts = 2`; retry only if the adapter reports `bytes_sent == 0`. Failure after bytes were sent → `UNKNOWN` (operator may reprint). A print left `CLAIMED` after a hub crash is recovered as `UNKNOWN`.

### 6.5 Pause / Resume / Boot recovery
- **`POST /pause`** sets `global_pause` and `paused_at`. The scheduler starts nothing, `/dm/claim` returns `204`, retries stop, and `pause.changed` goes out over WS. Extensions `release` any claimed action that has no checkpoint yet.
- **In-flight past `about_to_send`:** finishes and reports. `ack`/`resolve`/`cancel` keep working while paused. `checkpoint` returns `409 PAUSED`, so the worker aborts before sending.
- **`POST /resume`:** all `QUEUED` jobs get `run_at = now + cancel_window_sec` (fresh cancel window); pending actions' `expires_at` shifts by the paused duration; paused time never consumes attempts.
- **Boot recovery:** `QUEUED` jobs get a fresh window if younger than the action expiry, else `CANCELLED(EXPIRED_WHILE_DOWN)` + alert. `CLAIMED` DMs resolve by checkpoint (none → `PENDING`, set → `UNKNOWN`). `CLAIMED` prints → `UNKNOWN`.

### 6.6 Execution order and pacing
- DM executor concurrency = **1 per stream**; print is serial **per printer**.
- `/dm/claim` enforces `dm_min_gap_sec + random(0..dm_gap_jitter_sec)` (measured from the previous DM's `finished_at`; a DM itself already takes ~10–20 s of UI time), `dm_daily_cap`, and `auto_pause_after_failures` inside the same `BEGIN IMMEDIATE` transaction as the claim.

---

## 7. API and WebSocket Contracts (`/api/v1`)

**Auth:** the extension sends `X-Hub-Token`. The dashboard logs in once (`POST /auth/login {token}`) and receives an `HttpOnly; SameSite=Strict` cookie; cookie-authenticated mutating calls also require `X-Hub-Client: dashboard` (forces a preflight). WebSocket: first message `{type:"auth", …}` within 5 s or close; `Origin` checked on the handshake.
**On every request:** `Host` must be `127.0.0.1:<port>` or `localhost:<port>` (DNS-rebinding defense); `Origin` must be in `HUB_ALLOWED_ORIGINS` (dashboard origin + `chrome-extension://<stable-id>`); no wildcard CORS.

| Area | Endpoint | Purpose |
| :--- | :--- | :--- |
| Meta | `GET /meta` | `hub_version`, `min_extension_version`, `server_time`, `global_pause`, `dm_executor`, `features[]`. |
| Streams | `POST /streams:attach` | Start/resume a stream, open a session (`409 STREAM_ACTIVE_ELSEWHERE` unless `takeover`). |
| | `POST /streams/{id}/heartbeat` | Every 5 s: `{session_id, last_comment_seen_at, visible_comment_nodes, selector_stats, external_id_rate, tab_state}`. |
| | `POST /streams/{id}/end` | Close stream and session. |
| Ingest | `POST /events/comments` | One live comment (`201` new, `200` known). |
| | `POST /events/comments:batch` | Offline-buffer replay, in order, per-item results. |
| | `POST /streams/{id}/snapshot` | Reload reconciliation (§4.5). |
| | `POST /events/comments:update` | Edits, deletes, ID adoption, **`dm_state` changes** (drive badges and `UNKNOWN` reconciliation). |
| Read | `GET /comments` | `?stream_id&q&cursor&limit` (FTS5). |
| | `GET /comments/{id}` | Includes action-history badges. |
| Trigger | `POST /comments/{id}/trigger` | → `{job_id, run_at, server_time, actions[], dm_preview}`. |
| Jobs / actions | `POST /jobs/{id}/cancel` · `POST /actions/{id}/cancel` | Atomic cancel of `PENDING` work. |
| | `POST /dm/claim` | Claim next runnable DM (stream + active session scoped; `204` if none/paused/gap). |
| | `POST /actions/{id}/renew` · `/release` · `/checkpoint` · `/ack` | §6.3. |
| | `POST /actions/{id}/resolve` | `mark_sent` / `mark_not_sent`. |
| Control | `POST /pause` · `POST /resume` | Atomic; emit `pause.changed`. |
| Settings | `GET/PUT /settings` | Validated keys only. |
| Printers | `GET /printers` · `PUT /printers/{id}` · `POST /printers/{id}/test` | Test prints the multilingual sheet (§9.3). |
| Alerts | `GET /alerts` · `POST /alerts/{id}/ack` | Persisted. |
| Admin | `POST /admin/purge` · `GET /admin/export` · `GET /admin/diagnostics` | Retention, CSV, PII-stripped log bundle. |
| WS | `/ws` | Envelope `{v:1, type, ts, server_time, data}`. Types: `comment.created`, `comment.updated`, `job.queued`, `job.updated`, `action.updated`, `dm.ready`, `preflight.request`, `alert.raised`, `alert.acked`, `pause.changed`, `stream.health`, `settings.changed`. |

### Example ingest payload (fixture 001)
```json
{
  "schema_version": 1,
  "client_event_id": "5b1f0c1e-…",
  "stream_id": "…", "session_id": "…",
  "capture_mode": "live",
  "external_comment_id": "2288340568390182",
  "author_key": "e9dwlz4byc",
  "author_name": "ម៉ាក់ សៀវមុី",
  "author_profile_url": "https://www.facebook.com/e9dwlz4byc",
  "text": "សុំមេីលខោវអូន",
  "text_lang": "km-KH",
  "has_attachment": false,
  "posted_at_raw": "Saturday, December 19, 2026 at 9:16 PM",
  "video_offset_sec": 2260,
  "dm_state": "available",
  "parent_external_comment_id": null,
  "selector_profile": "fb-video-2026-12-a"
}
```
`posted_at_raw` and `video_offset_sec` are **optional** and may be null or omitted (they are absent on live comments). `posted_at_raw` contains `U+202F` when present; the hub normalizes it and parses with `%A, %B %d, %Y at %I:%M %p` (failure → `posted_at = NULL`, never an error).

**Contract rules:** every payload carries `schema_version`; the extension checks `min_extension_version` at startup and shows "please update" instead of misbehaving; breaking changes go to `/api/v2/`.

---

## 8. Extension (MV3)

### 8.1 Manifest essentials
- `key` field set so the extension ID is stable across installs (needed for the Origin allow-list).
- `host_permissions`: `https://www.facebook.com/*` + `http://127.0.0.1:8000/*`. `content_scripts.matches` / `all_frames` must **also cover whatever surface the composer opens on** (determined in Phase 0: popup chat, `messenger.com`, or Business Suite).
- `options.html`: hub URL, token, selector self-test.

### 8.2 Background worker
- WebSocket with first-message auth; **ping/pong every 20 s** (keeps the service worker alive; `chrome.alarms` at its minimum period is only a reconnect safety net); exponential backoff.
- **Leader election** per stream; **SPA navigation guard** (§5).
- **Offline buffer** in `chrome.storage.local`: ordered, capped (5,000 events / 4 MB), oldest-first eviction with a `dropped_count` alert on reconnect. Replay via `:batch`, each item with its `client_event_id`.
- Heartbeat every 5 s. Relays `dm.ready` and `preflight.request` to the right tab.

### 8.3 Content scripts

**observer.js**
- **List root:** find the first comment node, take `closest('[data-virtualized]').parentElement` as the root; fall back to `document.body`. Re-resolve if the root detaches.
- `MutationObserver` with `childList` + `subtree`, plus `attributes` limited to `data-virtualized`. A wrapper going `true` → `false` means a comment re-rendered; `false` → `true` means unloaded (ignore it, don't treat it as deleted).
- For each new node: settle (≤ 1.5 s for the permalink link; **never wait for the video offset or time tooltip**), extract via `selectors.json` (§8.5), emit. An in-memory `Set` of seen external IDs avoids resending within a page load. The hub is the real authority. **A comment is recognized by its article node plus author and text, never by a timestamp.**
- **Stamp the wrapper** (`[data-virtualized]`) with `data-hub-id=<comment id>` once the hub returns the row (the wrapper is the element most likely to persist as a placeholder; verify in Phase 0).
- Send the **snapshot** on attach; emit `comments:update` for edits/deletes.
- Track **`dm_state`** per comment from the action-row button text (`Send message` → `available`, `See response` → `replied`, neither → `none`) and emit `comments:update` whenever it changes. This is how replies sent outside the app, and `UNKNOWN` outcomes, get reconciled.
- Text extraction: concatenate text nodes; replace `img[alt]` (emoji) with its `alt`; ignore `aria-hidden` descendants. No text span → `text=''`, `has_attachment=1`.

**dm_worker.js** (the dangerous one, so it is strict; steps match §6.3)
1. Find the wrapper by `data-hub-id`. If it is gone → `COMMENT_NODE_GONE`.
2. If `data-virtualized="true"`, `scrollIntoView({block:'center'})` and wait ≤ 3 s for `false` and the article to appear (`REHYDRATE_TIMEOUT` otherwise). **Restore the operator's scroll position afterward.**
3. **Verify identity:** the article's `external_comment_id` equals the claimed ID (or, on tier 2, author + text match), otherwise `ID_MISMATCH`.
4. **Read `dm_state` inside this article only.** Exactly one `Send message` → `available`; `See response` → `replied` (`SKIPPED(ALREADY_REPLIED)`); neither → `none` (`SKIPPED(DM_UNAVAILABLE)`); more than one match → `AMBIGUOUS_BUTTON`.
5. **Click-safety assertions** immediately before each click (re-checked after any scroll, since layout can shift): the element is connected and visible, sits inside the expected container (the target article, or the dialog), and its normalized text still equals the expected label.
6. **Open the dialog** by clicking the article's `Send message`. Wait ≤ 8 s for **exactly one** private-reply dialog in the **ready** state (title, comment preview and composer all present; the skeleton shown first, with only an X and shimmer bars, is *not* ready). Then wait for the layout to settle (no size/position change for 300 ms) before any further step. Any other open dialog → `TAB_BUSY`.
7. **Verify the recipient from the dialog:** the title name equals `author_name` and the preview text matches the comment text (NFC, whitespace-normalized, prefix compare for long comments). Mismatch → close via X, `DIALOG_MISMATCH`. This is the last guard against messaging the wrong person.
8. **Fill the box inside the dialog** using the input method proven in Phase 0, read it back, compare to `rendered_text`, and wait for the dialog's Send button to enable.
9. **Checkpoint**, then click the **dialog's** `Send message` (scoped to the dialog; the identical button in the comment behind it is never touched). Never press Enter.
10. **Observe** `Sending…` → dialog closed → article `dm_state == replied` within 15 s and report per the §6.3 table.
11. **Allowed clicks, nothing else:** the article's `Send message`, the dialog's `Send message`, and the dialog's close (X) for aborting before the checkpoint or cleaning up after a failure. **Never click** `Go back to comment`, `Hide`, `Reply`, `Like`, `Follow back`, `See response`, `Delete, hide or report this`, `Downvote comment`, `React`. An attempted click on any of them throws.

### 8.4 Health and canary
`stream.health` is computed from heartbeats and shown as a banner:

| State | Condition | Banner |
| :--- | :--- | :--- |
| `OK` | Fresh heartbeats; comment nodes matched; external-ID rate healthy | — |
| `EXT_OFFLINE` | No heartbeat > 15 s | "Extension disconnected. DMs will wait or expire." |
| `SELECTORS_BROKEN` | `visible_comment_nodes == 0` on a matching URL > 30 s | "Facebook layout changed. Capture is not working." |
| `SELECTOR_DRIFT` | `external_id_rate < 90%`, or fallback strategies used for a key field > 20% over 5 min | "Some comments are captured on fallback selectors. Check soon." |
| `CAPTURE_STALLED` | Nodes visible but nothing new for `stall_warn_sec` | "No new comments for N s (quiet stream, or capture stalled)." |
| `TAB_DISCARDED` | Tab frozen/discarded or hidden long | "Facebook tab is inactive. Keep it open and visible; disable Memory Saver for facebook.com." |
| `SORT_NOT_NEWEST` *(unverified; Phase 0)* | The comment sort control reads something other than "Newest" | "Comments are not sorted by Newest. New comments may be missed or reordered." |

Each field's heartbeat stats record **which strategy index matched**, so drift is visible before it becomes a failure.

### 8.5 `selectors.json` (capture fields are real; DM-composer fields are Phase 0)

**Strategy model.** Each field is an ordered list; the first strategy yielding a valid, non-empty value wins and its index is reported in `selector_stats`. A strategy runs: `scope → css → filter → pick → extract → transform → validate`.

| Key | Meaning |
| :--- | :--- |
| `from` | Use the element resolved by another field as the scope. |
| `css` / `closest` / `parent` | Select within scope / walk up. |
| `text_equals` / `text_regex` | Filter candidates by normalized text (per-locale map). |
| `pick` | `first` or `one` (exactly one required). |
| `attr` / `extract` | Read an attribute / `text` / `profile_key`. |
| `query_param` / `path_regex` / `base64_regex` | URL parsing helpers (`group` selects the capture group). |
| `describedby_of` | Resolve the element referenced by another element's `aria-describedby`. |
| `transform` / `validate` | e.g. `hms_to_seconds`; a regex the value must match. |
| `contains_text` | Filter candidates whose text contains a per-locale string (e.g. the dialog). |
| `optional` | A missing value is **normal** (never an error, never a detection signal, never waited for). |

```json
{
  "profile_id": "fb-video-2026-12-a",
  "ui_locale_required": "en",
  "stream_url_patterns": ["^https://www\\.facebook\\.com/[^/]+/videos/(\\d+)"],

  "comment": {
    "node": [
      { "css": "div[role=\"article\"][aria-label^=\"Comment by \"]" },
      { "css": "a[href*=\"comment_id=\"]", "closest": "div[role=\"article\"]", "note": "locale-independent fallback" }
    ],
    "reply_node": [
      { "css": "div[role=\"article\"][aria-label^=\"Reply by \"]", "status": "UNVERIFIED" }
    ],
    "wrapper": [ { "closest": "[data-virtualized]" } ],

    "author_link": [
      { "css": "a[role=\"link\"][aria-hidden=\"false\"][href]:not([aria-label]):not([aria-describedby])", "pick": "first" }
    ],
    "author_name": [
      { "from": "author_link", "css": "span[dir=\"auto\"]", "pick": "first", "extract": "text" },
      { "attr": "aria-label", "regex": "^Comment by (.+?) \\d+ \\S+ ago$", "group": 1, "note": "last-resort fallback" }
    ],
    "author_key": [
      { "from": "author_link", "attr": "href", "extract": "profile_key" }
    ],

    "text": [
      { "css": "span[dir=\"auto\"][lang] div[dir=\"auto\"]", "pick": "first", "extract": "text" },
      { "css": "span[dir=\"auto\"][lang]", "pick": "first", "extract": "text" }
    ],
    "text_lang": [ { "css": "span[dir=\"auto\"][lang]", "pick": "first", "attr": "lang" } ],

    "permalink_link": [
      { "css": "a[role=\"link\"][aria-describedby][href*=\"comment_id=\"]", "pick": "first" }
    ],
    "external_comment_id": [
      { "from": "permalink_link", "attr": "href", "query_param": "comment_id", "validate": "^\\d+$" },
      { "css": "a[href*=\"comment_id=\"]", "pick": "first", "attr": "href", "query_param": "comment_id",
        "base64_regex": "^comment:\\d+_(\\d+)$", "group": 1, "validate": "^\\d+$" }
    ],
    "post_id": [
      { "from": "permalink_link", "attr": "href", "path_regex": "/videos/(\\d+)", "group": 1 },
      { "css": "a[href*=\"comment_id=\"]", "pick": "first", "attr": "href", "query_param": "comment_id",
        "base64_regex": "^comment:(\\d+)_\\d+$", "group": 1 }
    ],

    "posted_at_raw": [ { "describedby_of": "permalink_link", "extract": "text", "optional": true } ],
    "video_offset": [
      { "css": "div[role=\"button\"]", "text_regex": "^\\d{1,2}(:\\d{2}){1,2}$", "pick": "first",
        "extract": "text", "transform": "hms_to_seconds", "optional": true }
    ]
  },

  "dm": {
    "dm_state": {
      "available": [
        { "scope": "node", "css": "li[role=\"presentation\"] div[role=\"button\"]", "text_equals": { "en": "Send message" }, "pick": "one" },
        { "scope": "node", "css": "div[role=\"button\"]", "text_equals": { "en": "Send message" }, "pick": "one", "note": "fallback for the compact sidebar layout" }
      ],
      "replied": [
        { "scope": "node", "css": "li[role=\"presentation\"] div[role=\"button\"]", "text_equals": { "en": "See response" }, "pick": "one" },
        { "scope": "node", "css": "div[role=\"button\"]", "text_equals": { "en": "See response" }, "pick": "one" }
      ],
      "none": "neither found (the Page's own comment, window expired, etc.)",
      "status": "TEXT_CONFIRMED_BY_VIDEO_DOM_UNVERIFIED_FOR_COMPACT_LAYOUT"
    },
    "dialog":         { "css": "div[role=\"dialog\"]", "contains_text": { "en": "Send a private reply" }, "pick": "one", "status": "PENDING_DOM_CAPTURE", "note": "contains_text only matches once loaded; the skeleton has no text" },
    "dialog_ready":   { "all": ["dialog_title", "dialog_preview", "composer"], "timeout_sec": 8, "settle_ms": 300, "status": "PENDING_DOM_CAPTURE" },
    "dialog_title":   { "scope": "dialog", "text_regex": { "en": "^Message (.+)$" }, "group": 1, "status": "PENDING_DOM_CAPTURE" },
    "dialog_preview": { "scope": "dialog", "note": "comment preview block: name, text, 'a few seconds ago'", "status": "PENDING_DOM_CAPTURE" },
    "composer":       { "scope": "dialog", "note": "box with placeholder starting 'Send a message as'", "status": "PENDING_DOM_CAPTURE" },
    "dialog_send":    { "scope": "dialog", "css": "div[role=\"button\"]", "text_equals": { "en": "Send message" }, "pick": "one", "status": "PENDING_DOM_CAPTURE" },
    "sending_state":  { "scope": "dialog", "text_regex": { "en": "^Sending" }, "status": "PENDING_DOM_CAPTURE" },
    "dialog_close":   { "scope": "dialog", "attr": "aria-label", "equals": { "en": "Close" }, "use": "abort_only", "status": "PENDING_DOM_CAPTURE" },
    "success_signal": { "all": ["dialog_gone", "dm_state == replied"], "timeout_sec": 15, "status": "FLOW_CONFIRMED_BY_VIDEO" },
    "error_signal":   { "status": "PENDING_PHASE0" },
    "blocked_dialog": { "status": "PENDING_PHASE0" },
    "never_click": {
      "texts":  { "en": ["Hide", "Reply", "Like", "Follow back", "Go back to comment", "See response"] },
      "labels": { "en": ["Delete, hide or report this", "Downvote comment", "React"] }
    },
    "click_allowlist": ["dm_state.available (inside the target article)", "dialog_send (inside the dialog)", "dialog_close (abort / cleanup only)"]
  },

  "self_test": {
    "min_comment_nodes": 1,
    "require_fields": ["author_name", "author_key", "text|has_attachment", "external_comment_id", "post_id"],
    "dm_state": "available|replied|none"
  }
}
```

**Helper definitions:**
- `profile_key` = first path segment of the link; or the `id` query param when the path is `profile.php`. All other query params are dropped.
- The name anchor is distinguished from its siblings: the avatar link is `aria-hidden="true"`, and the timestamp link has an `aria-label` and `aria-describedby`.
- The `Follow back` and video-offset elements are both `div[role="button"]`, so name extraction is anchored on the link, and the offset (when present at all) is matched by its regex. **It is optional and never used to decide that something is a comment.**
- **`dm_state`** comes from the action-row button text (`Send message` / `See response`). The dialog's own `Send message` button is a different element: it is only ever resolved with `scope: dialog`, because both buttons coexist in the DOM while the dialog is open.
- **Language requirement:** Facebook UI must be **English** (`Comment by`, `Send message`, `Reply`). The locale-dependent strategies (`aria-label` prefix, `Send message`) are the ones to translate if the operator ever changes the UI language. The ID-based fallbacks keep working.
- **Updates:** edit this file and reload the extension (no remote code or remote config). `profile_id` is stored on every session so a bad profile is traceable.

---

## 9. Printing (58 mm, Khmer / English / Chinese)

### 9.1 Pipeline
```text
PrintTicket (data) ──► TicketRenderer ──► 1-bit raster (width_px × N) ──► PrinterAdapter ──► PrintResult
                                                                              │
                       windows_raw (RAW ESC/POS) · windows_gdi (bitmap) · network_tcp · html_preview
```
- `PrintTicket`: `receipt_no (= comment.seq)`, `stream_label`, `local_time`, `video_offset` (**optional**, printed only if present), `author_name`, `comment_text` (latest edit), `text_lang`, `copies`.
- `PrintResult`: `{ok, error_code, bytes_sent}`; codes `PRINTER_OFFLINE`, `PAPER_OUT` (when status readable), `TIMEOUT`, `ADAPTER_ERROR`.
- Blocking spooler/socket calls run in a thread executor with timeouts. Serial per printer.

### 9.2 Renderer
- **Per-printer config:** `width_px` (typically **384** for 58 mm at 203 dpi; verify with the model), `min_font_px` (≥ 24 for Khmer/Chinese), `feed_lines`, `cut` (many 58 mm printers have none).
- **Fonts bundled:** a Latin font, Noto Sans Khmer, Noto Sans SC. **Segment text by script** and pick a font per run (Pillow has no automatic fallback). `text_lang` is only a hint.
- **Shaping:** Khmer requires a complex-script shaper. Primary renderer: **Pillow + Raqm** (HarfBuzz/FriBiDi; may need extra DLLs on Windows). **Gate:** the Khmer test sheet must render correctly in Phase 0b. If it doesn't, switch `renderer` to the alternative (headless Chromium or Qt text layout) behind the same interface.
- **Wrapping:** break at grapheme clusters (`regex` `\X`) at minimum, ideally with an ICU break iterator for Khmer and Chinese. Never split a cluster.
- **Binarization:** render 1-bit with a fixed threshold, or 2× then downsample then threshold. No dithering for text.
- **Emoji stripping:** use `\p{Extended_Pictographic}` / `\p{Emoji_Presentation}` (**not** `\p{Emoji}`, which also matches digits, `#`, `*`). Keep ZWSP/ZWNJ/ZWJ next to Khmer/Chinese characters. Unsupported glyphs are removed, never printed as boxes.
- **Default layout** (`ticket_layout.json`, replace with the operator's real receipt format when provided):
  ```text
  ────────────────────────
  #0042                21:16
  <author_name>
  ────────────────────────
  <comment_text, wrapped>
  ────────────────────────
  <stream_label>        (+ video offset only if present)
  ```

### 9.3 Adapters and the test sheet
- **`network_tcp`:** ESC/POS raster (`GS v 0`) sent in **strips** (≤ 128 rows) to protect small printer buffers; reports `bytes_sent`.
- **`windows_raw`:** `win32print` datatype `RAW`, same ESC/POS bytes, for drivers that pass raw data through.
- **`windows_gdi`:** draws the bitmap through the driver, for printers that don't accept raw ESC/POS.
- **`html_preview`:** 58 mm-wide preview for development.
- The printer kind is chosen at setup using the **test sheet** (`POST /printers/{id}/test`): the **two real strings from fixture 001** (Khmer name and Khmer comment), Khmer subscripts and stacked clusters, mixed KM/EN/ZH lines, a long wrapped line, digits, and a stripped-emoji line.
- `win32print` makes the Windows adapters Windows-only (stated, not hidden).

---

## 10. Dashboard (`web/`)

- **Live feed:** newest first; **freeze-on-hover/scroll** with an "N new" pill so cards don't move under the cursor; per-stream filter; FTS5 search; `snapshot` and `possible_duplicate` badges; each card shows author, text, local time, and the video offset **only when present**.
- **Per-comment badges:** `Printed ×N`, `DM: sent / failed / unknown / expired`, and a **`Messaged`** badge whenever `dm_state = replied` (labelled `external` if the reply was not sent by this app), plus a per-author hint ("DM'd 2 comments ago"). Informational, not blocking.
- **DM button states** (disabled, with a reason): no message button; **already replied (`See response`)**; extension offline; node not on page; paused; daily cap reached. Before enabling, the hub may send a `preflight.request` over WS (≤ 800 ms) to confirm the wrapper exists and `dm_state` is `available` right now (the stored value is not trusted).
- **Job toasts:** server-authoritative countdown (uses the `server_time` offset), **rendered DM preview**, Cancel (job-level), per-action status.
- **Pause All** (always visible), **health banner** (§8.4), **alerts drawer** (persisted, repeats collapsed, acknowledge).
- **UNKNOWN resolution dialog:** explains the situation; *Mark sent* / *Mark not sent* / *Open conversation*.
- **Settings:** DM template with live preview, pacing and caps, printers + test sheet, retention, stream label.

### DM template sanitization (server-side, at trigger)
Variables: `{author_name}`, `{author_first_name}`, `{comment_text}`, `{receipt_no}`. Remove control characters and newlines, strip URLs, collapse whitespace, truncate `author_name` (60) and `comment_text` (200) with "…", escape braces in inserted values. The final string is stored in `payload_json` (settings changes affect only new jobs).

---

## 11. Phased Plan

> **Execution note (v7):** Phase 0 is run **by the operator** against live Facebook and the real printer; implementers cannot run it. Phases 1 and 3, and the fake-page parts of 2 and 4, are built first (`docs/TASKS.md`). The **go/no-go gate applies to enabling DMs in production**, not to writing the code. The DM path ships with `dm_enabled=false` until the operator signs off Phase 0 (Rule 27).

### Phase −1 — Inputs (status)
| # | Input | Status |
| :--- | :--- | :--- |
| 1 | Comment node HTML, with Send message button, on a Page video | **Received** (fixture 001) |
| 1b | A comment from a **currently live** video (to confirm the permalink link exists) · a comment showing **See response** · the Page's own pinned comment · a **reply** · a comment with emoji/mention/link/sticker | **Needed** (save as fixtures 002–006). Fixture 001 came from a replay. |
| 2 | Screen recording of the DM flow | **Received** (`sendmessage.mp4`): dialog, composer, `Sending…`, dialog closes, button becomes `See response`. **Still needed:** the **DOM** of the dialog (outer HTML while open, after typing, and during `Sending…`), and a **failed** send (for example a comment past the reply window, or the network off). |
| 3 | UI language and acting identity | **English UI confirmed.** Confirm you are viewing as the **Page admin**. |
| 4 | Printer model, driver, connection, printable width, cutter, OS test print | **Needed** |
| 5 | Receipt layout and sample strings | **Partial.** Khmer samples received. Receipt layout needed (default in §9.2). |
| 6 | Peak comments per minute, typical stream length | **Needed** |

### Phase 0 — Live feasibility spike (throwaway code, test account/Page)
**0a Capture + DM**
- Capture recall **≥ 99%** against a manual count over a 15-minute live test, on a replay *and* a currently live video.
- **Reload safety:** 5 reloads mid-stream with repeated "Mine" comments → **0 lost, 0 duplicates** with external IDs present. Then force-disable the permalink strategy and verify the tier-2 path loses nothing (≤ 1 flagged duplicate per 100).
- Confirm the `data-virtualized` wrapper persists when unloaded and that `scrollIntoView` rehydrates it. If not, redesign node relocation before continuing.
- Confirm reply structure and a comment without the button.
- **19 of 20** test DMs delivered to a second test account (replay-video comment *and* live comment). The **success signal (dialog closed + button reads `See response`) is detected within 15 s on every delivered one**; the failure signal is captured by forcing a failure.
- Capture the **dialog DOM** and decide the typing method (`textarea` vs rich-text editor). The text, **including Khmer and Chinese**, must read back exactly, and Send is clicked without Enter.
- The dialog **ready gate** works: identity is never checked against the loading skeleton, including with the network throttled (slow 3G) so the skeleton lasts several seconds; no false `DIALOG_MISMATCH` in 20/20.
- The dialog identity check works: title name and comment preview match for 20/20, and a deliberate mismatch is detected.
- Know the **reply window** (what the button shows on an old comment) and confirm that a comment reading `See response` cannot be messaged again.
- Confirm the dialog lives in the **same document** (no iframe or other domain) so `manifest.json` needs no extra surfaces.
- **20 sequential sends** at gap ≥ 8 s, no warning or challenge.
- Confirm the comment sort **Newest** assumption and what **Most relevant** does.
- Save anonymized DOM fixtures (both layouts: replay page and compact live sidebar).

**0b Printing**
- The Khmer / English / Chinese test sheet (including the two real strings) printed on the real 58 mm printer via the intended path (RAW, GDI, or TCP) and **reviewed by a Khmer reader**.
- Decide `renderer` (Raqm vs alternative), `width_px`, `min_font_px`.

**Go / No-Go:** all criteria met → proceed. If DM delivery is unreliable, any warning appears, or the success signal can't be detected → **switch `dm_executor` to `graph_api` (§12)** and keep capture + print unchanged. If only 0b fails → change the renderer; do not skip.

### Phase 1 — Core hub (no Facebook, no hardware)
Schema + migrations, auth, repositories with CAS, scheduler/reaper, pause/resume, boot recovery, pacing, event bus, alerts, dashboard shell, **fake executors** (fake DM worker, fake printer).
**Exit:** automated tests for every transition, pause/resume, boot recovery, aggregation table, expiry, idempotency and the active-action guard; a **cancel-vs-start race test** (1,000 trials, never both succeed); `kill -9` mid-queue then restart recovers jobs; mock comments appear live; reconciliation tests for tier 1 and tier 2, including ID adoption.

### Phase 2 — Capture bridge
`background.js`, `observer.js`, real `selectors.json`, leader election, SPA guard, heartbeat/health, offline buffer, snapshot reconciliation.
**Exit:** the Phase 0 recall and reload criteria on the real extension; hub down 60 s → buffer replays in order with 0 loss; a second tab is refused; navigating to another video ends the stream with a prompt; simulated broken selectors raise `SELECTORS_BROKEN` within 30 s; fixture 001 passes the `self_test`.

### Phase 3 — Print vertical slice
Renderer, adapters, ticket layout, printer settings/test sheet, print actions end-to-end through the queue. (Print comes before DM: low risk, early value, and it exercises the full job pipeline with a deterministic side effect.)
**Exit:** 100 consecutive prints with no duplicates or losses; offline printer → `FAILED` + alert (no bytes sent); the Khmer/EN/ZH ticket matches the approved reference; crash mid-print → `UNKNOWN`.

### Phase 4 — DM worker
`dm_worker.js`, template editor/preview, preflight, protocol §6.3, retry policy, resolution UI, never-click tripwire.
**Exit:** 20/20 delivered or correctly classified; killed tab after checkpoint → `UNKNOWN`, never double-sent; pause mid-DM behaves per §6.5; `DM_UNAVAILABLE` disables the button with a reason; auto-pause fires after 3 consecutive failures; a test proves a click on `Hide`/`Reply`/`Go back to comment`/menu throws; a dialog for the wrong person is closed without sending; an `UNKNOWN` DM whose comment later reads `See response` reconciles to `DONE` automatically.

### Phase 5 — Bind Print + DM, hardening
Bound jobs, `PARTIAL`/`UNKNOWN` display, alert collapsing, UI polish, diagnostics bundle.
**Exit:** a bound job with a failing DM → `PARTIAL`, shown clearly; cancel during countdown cancels both.

### Phase 6 — Packaging & operations
Installer (PyInstaller or equivalent), auto-start, first-run token generation (stored under `%APPDATA%\comment-hub\`), DB backup on start (keep 7), log rotation, retention purge, export, README (single worker, English UI, Memory Saver).
**Exit:** a non-developer installs and runs a full test stream from the README alone.

### Phase 7 — Optional
VPN/remote mode (TLS, per-device tokens) · Graph executor (if not already needed) · `EntitlementProvider` and billing.

---

## 12. Platform Risk and the Messenger Platform Fallback

- **Risk statement:** the DOM path automates a Page inbox through the web UI. Meta can restrict the account or Page. Mitigations: manual-only actions, serial pacing with jitter, daily cap, auto-pause on failures and blocked dialogs, single tab, exact-match clicking, and a prominent Pause All.
- **Switch criteria (decided at Phase 0, re-checked in production):** < 19/20 delivery, any warning/challenge/block, success signal not reliably detectable, or Meta rule changes.
- **`DmExecutor` abstraction:** the state machine, checkpoint rule, retry policy, pacing, and UI are identical. Only the executor changes: `extension` (pull, §6.3) or `graph_api` (hub-side push: record `about_to_send`, call the API, map the result to `DONE`/`FAILED`/`UNKNOWN`).
- **What the Graph path adds:** a Meta app with App Review and Page permissions, a **public HTTPS webhook** for comments (a tunnel or small relay, which conflicts with pure local-first), and Meta's private-reply rules (the dialog text confirms this UI is the *private reply* feature: one reply per comment within a limited window; verify current limits). **App Review has lead time. Decide at Phase 0 whether to start it in parallel.**
- The comment *source* (webhook instead of DOM) is a separate adapter emitting the same events; the executor swap is independent of it.

---

## 13. Security and Privacy

- Bind `127.0.0.1` only. Token generated on first run (`secrets.token_urlsafe(32)`), stored under `%APPDATA%\comment-hub\` with user-only permissions. A plaintext token in `chrome.storage.local` is accepted for a single-operator machine.
- Host/Origin validation, WS first-message auth, custom-header CSRF protection for cookie sessions (§7).
- **PII:** the DB holds buyers' names, profile handles, and comment text. `retention_days` purge, "delete stream data" button, CSV export. Raw hrefs, tracking tokens, and avatar URLs are never stored. No full comment text or handles in logs above `DEBUG`. The diagnostics bundle strips PII. **Fixtures are anonymized before they enter version control.**
- DB backed up on start; migrations via Alembic.

---

## 14. Testing

- **DOM fixtures** (`tests/fixtures/`, anonymized): 001 is the uploaded element; add 002–005 from Phase −1. Observer and dm_worker run against them (Playwright with the extension loaded) in CI.
- **A local fake Facebook page** mimicking the recorded structure (virtualized feed, action row with Send message / See response / Hide, the private-reply dialog with its box, `Sending…` state and success/failure signals) for end-to-end tests without touching Facebook.
- Unit/property tests for the state machine, aggregation, reconciliation (tier 1, tier 2, adoption), pause arithmetic, boot recovery, sanitization, URL/ID extraction, and the never-click tripwire.
- Contract tests for `schemas.py` between extension and hub; a fake for every adapter and executor.

---

## 15. Directory Structure
```text
comment-hub/
├── extension/
│   ├── manifest.json          # stable "key", host_permissions, content_scripts (+composer surfaces)
│   ├── selectors.json         # declarative selectors only (§8.5)
│   ├── background.js          # WS, heartbeat, leader election, SPA guard, offline buffer, api client
│   ├── observer.js            # capture, snapshot, wrapper stamping
│   ├── dm_worker.js           # scroll-to, verify, click-safety, fill, checkpoint, send, confirm
│   ├── selector_engine.js     # strategy runner shared by observer and dm_worker
│   └── options.html / .js     # hub URL, token, selector self-test
├── backend/
│   ├── app/
│   │   ├── main.py            # wiring, middleware (auth, Host/Origin), single worker
│   │   ├── config.py          # HUB_HOST, HUB_PORT, HUB_ALLOWED_ORIGINS, HUB_AUTH_TOKEN
│   │   ├── schemas.py         # versioned Pydantic contracts
│   │   ├── db.py              # connection, pragmas, repositories
│   │   ├── core/              # job_state.py (CAS), scheduler.py, reaper.py, pacing.py, event_bus.py, health.py, identity.py
│   │   ├── executors/dm/      # base.py, extension.py, graph_api.py (optional)
│   │   ├── printing/          # ticket.py, renderers/(pillow_raqm.py, chromium.py), adapters/(windows_raw.py, windows_gdi.py, network_tcp.py, html_preview.py)
│   │   ├── adapters/billing/  # base.py, allow_all.py (future)
│   │   └── api/v1/            # meta, streams, events, comments, jobs, actions, control, settings, printers, alerts, admin
│   ├── migrations/            # Alembic
│   ├── fonts/                 # bundled Latin / Khmer / SC fonts
│   └── requirements.txt
├── web/                       # dashboard
├── tests/                     # unit, contract, fixtures/, fake_facebook/, e2e/
└── docs/                      # README (single worker, install, English UI, Memory Saver), runbook
```

---

## 16. Golden Rules for AI Agents

1. **Never drop a comment you can't prove is identical.** Prefer a flagged visible duplicate (G1).
2. **Identity order:** `external_comment_id` first; fingerprint + `occurrence_index` only as the fallback. Never reject on fingerprint alone. `client_event_id` is for retries only.
3. **Selectors live only in `selectors.json`.** Declarative data; no code; no remote config. **Never select by CSS class name** (they are obfuscated).
4. **Never store raw hrefs, tracking tokens (`__cft__`, `__tn__`), or avatar URLs.** Keep only canonical profile paths and numeric IDs.
5. **No side effects in API routes.** Jobs → scheduler → workers.
6. **Transitions only via `job_state.py`**, with compare-and-set SQL and job recompute in the same transaction.
7. **Pause blocks new work, never reporting.** `checkpoint` returns `409 PAUSED`; `ack`/`resolve`/`cancel` keep working.
8. **No checkpoint, no Send.** If `about_to_send` can't be recorded, abort before clicking.
9. **After checkpoint: never auto-retry.** Uncertain → `UNKNOWN`.
10. **Click only what you can prove.** Inside the target article, exact text `Send message`, exactly one match, re-verified right before the click. Never click `Hide`, `Reply`, `Like`, `Follow back`, or any menu.
11. **Stale actions expire; they never fire.** Enforce `expires_at` on every claim and start; give fresh cancel windows after pause or restart.
12. **Every terminal failure persists an alert and offers manual retry.** "Drop" never means silent.
13. **Never fill the composer with unsanitized text; never press Enter to send.**
14. **Claims are scoped to stream + active session + lease token.** Stamp the **wrapper**, verify the ID before acting, and refuse on `post_id` mismatch.
15. **One hub worker, one capture tab.** Enforce it in code.
16. **Content scripts never call the hub.**
17. **Printer adapters receive rasters, import no web/DB code, and report `bytes_sent`.**
18. **Emoji-strip with `Extended_Pictographic`/`Emoji_Presentation`, never `\p{Emoji}`; never strip joiners next to Khmer/Chinese.**
19. **No PII in logs above `DEBUG`; fixtures are anonymized.**
20. **Every adapter and executor ships with a fake. Every state-machine change ships with a test.**
21. **Contract-first:** change `schemas.py` only with versioning or a same-task producer/consumer update.
22. **A timestamp or video offset is never a detection, identity, or fingerprint signal.** It is optional display data, absent on live comments, and the observer never waits for it.
23. **Two buttons read `Send message`.** The one in the comment and the one in the dialog are different elements: always resolve them with their own scope (article vs dialog).
24. **Verify the recipient from the dialog (title name + comment preview) before the checkpoint.** A mismatch closes the dialog without sending.
25. **Success = dialog closed AND the comment's button reads `See response`.** Anything less after Send is `UNKNOWN`, which `dm_state` evidence can later reconcile. Never auto-retry.

26. **"Dialog present" is not "dialog ready".** The dialog opens as a loading skeleton and then re-lays out. Verify identity, fill, and click only after the ready gate and a 300 ms layout settle.

27. **Fail closed on unverified selectors.** A selector profile containing any entry with `status` `PENDING_DOM_CAPTURE` or `PENDING_PHASE0` that the DM flow needs makes `dm_worker.js` refuse to run (`SELECTOR_PROFILE_NOT_APPROVED`) and the hub keeps `dm_enabled=false`. Only Phase 0 sign-off flips the profile to approved. Nobody invents a selector for a pending entry.

---

## 17. Traceability: Changes in the Final Version

| Source | Change |
| :--- | :--- |
| **DOM sample** | Real selectors for node, author, name, text, language, permalink, comment/post IDs, absolute time, video offset, and the exact **Send message** button (§8.5). |
| DOM sample: numeric comment ID | Identity is now exact (tier 1). The fingerprint path is a fallback (`sha1(author_key | normalized_text)` only; offset and time are excluded, see Rule 22). Added ID adoption and drift alert `external_id_rate` (§4, §8.4). |
| DOM sample: `data-virtualized` | Stamp the wrapper, rehydrate via `scrollIntoView`, restore the operator's scroll position, and a new `REHYDRATE_TIMEOUT` code (§8.3). |
| DOM sample: adjacent Hide / report controls | Strict exact-match click rules, tripwire list, and Golden Rule 10 (G8). |
| DOM sample: video URL and ID | `streams.post_id`, SPA-navigation guard, `STREAM_MISMATCH` (§5). |
| DOM sample: Khmer name and text, `lang="km-KH"` | Khmer is the primary language. `text_lang` hint, real strings in the test sheet, and anonymized fixtures. |
| DOM sample: tracking tokens and signed avatar URLs | Never store raw hrefs or avatar URLs (Rule 4). |
| v3 review items | All v3 mechanisms retained: checkpoint protocol, expiry, pause semantics, aggregation table, retry policy, pacing, heartbeat/health, raster printing, Graph fallback. |
| **Operator correction** | The video offset / timestamp is **not** a way to detect a comment. It is optional (absent on live comments), excluded from the fingerprint, never waited for, and never required (§0.1 row 7, §4.2, Rule 22). |
| **Screen recording** | The DM flow is now exact: the comment's button opens a private-reply dialog, the dialog's box and Send button, a ~3–4 s `Sending…`, the dialog closes, and the button becomes `See response` (§0.3, §6.3, §8.3). |
| Recording: `See response` | New `dm_state` (`available` / `replied` / `none`) replaces `has_message_button`. It is the success signal, the duplicate guard (`ALREADY_REPLIED`), the `UNKNOWN` auto-reconciler, and a dashboard badge. |
| Recording: two `Send message` buttons | Strict scoping (article vs dialog), a click allowlist, and Rule 23. |
| Recording: dialog shows name and comment preview | Recipient verification before the checkpoint (`DIALOG_MISMATCH`, Rule 24). |
| **Recording review (v6)** | The dialog appears first as a ~1 s loading skeleton and then re-lays out. Added a ready gate and layout settle (§0.3, §6.3 ④, §8.3 step 6, selectors `dialog_ready`), an 8 s timeout, a Phase 0 slow-network test and Rule 26. Re-confirmed against the frames: ~3–4 s `Sending…`, the dialog closing by itself, `Send message` → `See response`, and the Page's own pinned comment showing only Reply / Unpin. |
| **Handoff (v7)** | Added §18 (closed stack decisions, blocked-input register B1–B6, definition of done), Rule 27 (fail closed on pending selectors), `AGENTS.md`, `docs/TASKS.md`, extracted `selectors.json` and reference schema. |
| Remaining unknowns | Enumerated in §0.4 and made explicit Phase 0 criteria: the dialog DOM, the failure signal, the reply window, whether live comments carry the permalink, replies, virtualization, sort order, and the printer. |

---

## 18. Implementation Decisions and Handoff

### 18.1 Closed technical decisions (do not reopen without a blueprint change)
| Area | Decision |
| :--- | :--- |
| Backend | Python 3.12, FastAPI, uvicorn (1 worker), Pydantic v2. |
| DB | SQLite WAL. **SQLAlchemy 2.0 Core** (no ORM) + **Alembic**; one writer connection behind an `asyncio.Lock`; blocking DB calls run via `run_in_threadpool`. State changes use `BEGIN IMMEDIATE` + compare-and-set SQL (§2, §6). |
| Time | Scheduling fields (`run_at`, `expires_at`, `next_attempt_at`, `lease_expires_at`) are **unix seconds (float, server clock)**. `*_at TEXT` columns are **UTC ISO-8601** (`2026-12-20T14:42:00Z`). An injectable `Clock` is used everywhere so tests control time. |
| IDs | `uuid4` strings for streams, sessions, jobs, `client_event_id`, lease tokens. |
| Errors | Every non-2xx returns `{ "error": { "code": "UPPER_SNAKE", "message": "…", "detail": {…} } }`. Codes are the ones used in this document (`ACTIVE_ACTION_EXISTS`, `STREAM_ACTIVE_ELSEWHERE`, `LEASE_LOST`, `PAUSED`, …). |
| Pagination | Cursor = opaque base64 of the last `id`; `limit` default 50, max 200. |
| Config | Env vars / `.env` (see `.env.example`); `HUB_PORT` default `8000`. |
| Printing | Pillow + Raqm (HarfBuzz). Windows-only adapters (`win32print`) are imported lazily and guarded so the suite runs on Linux/macOS CI. |
| Dashboard | Plain HTML + ES modules + CSS, **no build step, no framework**, served by the hub from `web/`. |
| Extension | MV3, plain JavaScript, **no bundler**. Content scripts are **classic scripts** (no `import`); `selector_engine.js` is listed first in `content_scripts.js` and exposes a global. `background.js` is the only ES-module worker. |
| Tests | `pytest`, `pytest-asyncio`, `hypothesis`; Node `node:test` for `selector_engine.js`; Playwright (Chromium with the extension) for e2e against `tests/fake_facebook/`. |
| Lint / format | `ruff` (lint + format), `mypy --strict` on `backend/app/core`. One command, `make check`, runs everything. |

### 18.2 What can start now, and what is blocked
**Unblocked (build in the order of `docs/TASKS.md`):** Phase 1 (core hub with fake executors), Phase 3 (printing: renderer, adapters, test sheet, fakes), and Phase 2/4 against the **fake Facebook page** and the synthetic fixtures.

**Blocked on the operator.** Implementers stub these, mark the code `TODO(B#)`, keep building, and never guess:
| ID | Blocked item | Needed from the operator | Until then |
| :--- | :--- | :--- | :--- |
| B1 | Real fixture 001 and fixtures 002–006 | Anonymized outer HTML of the comment nodes (`tests/fixtures/README.md`) | Use `tests/fixtures/synthetic/*`, generated from §0.2 and §8.5 and labeled synthetic. |
| B2 | Private-reply dialog DOM (skeleton, loaded, typed, `Sending…`) | DevTools captures | `dialog*` selectors stay `PENDING_DOM_CAPTURE`. The fake page implements the *recorded behavior* (§0.3) with its own DOM, and Rule 27 keeps the real profile fail-closed. |
| B3 | Failure signal, blocked dialog, reply window | A forced failed send; an old comment | `error_signal` / `blocked_dialog` stay pending. The fake page simulates failures so the state machine is tested. |
| B4 | Live-comment permalink presence, reply structure, virtualization, sort behavior | Phase 0a live test | Tier 1 and tier 2 are both implemented and tested; no assumption about which one live comments use. |
| B5 | Printer model, driver, width, cutter, receipt layout | Operator | `html_preview` + default layout (§9.2); `width_px=384`. |
| B6 | Phase 0 go/no-go (§11) | Operator runs the live spike | `dm_executor=extension` is built but `dm_enabled=false` by default (Rule 27). |

### 18.3 Definition of done (every task)
1. Code and tests are ready to merge and `make check` is green.
2. A state-machine change ships with a transition test (Rule 20); an adapter or executor ships with a fake.
3. No selector appears outside `selectors.json`, and none uses a CSS class (Rule 3).
4. No real Facebook traffic, no real DMs, and no real PII in the repo or in logs above `DEBUG` (Rules 4, 19).
5. A deviation from this blueprint is recorded in `docs/DECISIONS.md` (what and why), never done silently.
