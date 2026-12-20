# TASKS — ordered implementation tickets

Work top to bottom. Each ticket: **Goal · Depends · Done when**. Section refs (§) point to `BLUEPRINT.md`. `B#` = blocked-input register (§18.2): stub it, mark `TODO(B#)`, continue.

## Track A — Core hub (Phase 1, no Facebook, no hardware)

**T01 Repo scaffold.** Dirs per §15, `pyproject`/ruff/mypy config, `Makefile`, `package.json` (node:test, Playwright), CI script. · Depends: none · Done when: `make setup && make check` passes on an empty-but-wired repo.

**T02 Config, clock, schemas, error envelope.** `config.py`, `Clock` (+ fake), versioned Pydantic `schemas.py` (every payload carries `schema_version`), error envelope (§18.1). · Depends: T01 · Done when: schema round-trip tests incl. the fixture-001 ingest payload from §7 (optional fields null/omitted).

**T03 DB + migrations.** `db.py` (pragmas, single writer lock, `BEGIN IMMEDIATE` helper), Alembic initial migration identical to `docs/schema.reference.sql` incl. FTS5 triggers and both partial unique indexes. · Depends: T02 · Done when: migration up/down test; schema diff test vs reference SQL; FTS stays in sync on insert/update/delete.

**T04 `job_state.py` + aggregation.** CAS transitions, recompute in the same transaction, aggregation table (§6.2). · Depends: T03 · Done when: a test for **every** transition in §6.1; aggregation table exhaustively tested (property test over action-status multisets); `ux_active_action` blocks a second active action for the same comment+type.

**T05 Identity (`core/identity.py`).** Tier 1 (external ID), tier 2 (fingerprint + `occurrence_index`), orphan adoption, snapshot multiset reconcile (§4). · Depends: T03 · Done when: tests for idempotent replay (`client_event_id`), same ID twice → one row, repeated identical comments from one author stay separate, adoption, adoption-conflict → `possible_duplicate_of`, reload of 80 visible comments inserts only unknown ones, **no timestamp/offset ever affects identity**.

**T06 Streams + ingest API.** `streams:attach` (leader election, `409 STREAM_ACTIVE_ELSEWHERE`, `takeover`), heartbeat, end, `/events/comments`, `:batch`, snapshot, `:update` (edits, deletes, ID adoption, `dm_state`), `post_id`/`STREAM_MISMATCH`. · Depends: T04, T05 · Done when: API tests for 200 vs 201, batch ordering, second tab refused, mismatch rejected.

**T07 Trigger, scheduler, reaper, pacing, pause/resume, boot recovery.** §6.2–6.6. · Depends: T04, T06 · Done when: **cancel-vs-start race test, 1,000 trials, never both succeed**; expiry never fires stale work; pause/resume arithmetic (fresh windows, shifted expiries, attempts not consumed); boot recovery rules (`CLAIMED` DM resolves by checkpoint; `CLAIMED` print → `UNKNOWN`); `kill -9` mid-queue restart test; DM gap/daily-cap/auto-pause-after-3-failures inside the claim transaction.

**T08 DM action API + fake DM worker.** `/dm/claim`, `/renew`, `/release`, `/checkpoint`, `/ack`, `/resolve`; late-ack reconciliation; `dm_state` evidence reconciling `UNKNOWN` → `DONE`; retry table §6.4. · Depends: T07 · Done when: a Python fake worker drives every row of the §6.3 outcome table and the §6.4 retry table; checkpoint returns `409 PAUSED` while paused and the fake worker aborts without "sending"; killed after checkpoint → `UNKNOWN`, never re-sent.

**T09 Security middleware + WS.** Token auth, Host/Origin checks, cookie login + `X-Hub-Client`, WS first-message auth (5 s), event bus, envelope `{v:1,type,ts,server_time,data}` (§7, §13). · Depends: T06 · Done when: DNS-rebinding and wrong-Origin tests; WS auth timeout test; all event types emitted by the right transitions.

**T10 Alerts, health, settings, admin.** Persisted deduped alerts, `stream.health` states (§8.4), validated settings, retention purge, CSV export, PII-stripped diagnostics. · Depends: T06 · Done when: each health state reachable in a test via simulated heartbeats; template sanitization tests (§10).

**T11 Dashboard (no build).** Live feed with freeze-on-hover and "N new", search, badges, toasts with server-authoritative countdown + DM preview, Pause All, health banner, alerts drawer, UNKNOWN resolution dialog, settings, printer test (§10). Works against the fake workers. · Depends: T09, T10 · Done when: Playwright smoke test: mock comments appear live, trigger → countdown → cancel works, DM button shows the correct disabled reason in each state.

## Track B — Printing (Phase 3)

**T12 Ticket + renderer.** `PrintTicket`, script segmentation, per-script fonts (bundle Noto Sans Khmer / SC + a Latin font into `backend/fonts/`), Pillow+Raqm shaping, grapheme-cluster wrapping (`regex` `\X`), emoji stripping (`Extended_Pictographic`/`Emoji_Presentation`, never `\p{Emoji}`; keep joiners next to Khmer/CJK), 1-bit thresholding, default layout (§9.2). · Depends: T02 · Done when: golden-image tests for the test sheet and a sample ticket; a **Khmer shaping gate** test (subscripts and stacked clusters render as shaped, not as separated base glyphs; fails loudly if Raqm is unavailable); no cluster is ever split. **B5:** reviewed by a Khmer reader later.

**T13 Adapters + fakes.** `network_tcp` (ESC/POS `GS v 0` in ≤128-row strips, reports `bytes_sent`), `windows_raw` and `windows_gdi` (lazy, guarded `win32print` import), `html_preview`, fake adapter. · Depends: T12 · Done when: byte-level tests of the ESC/POS stream against a local fake TCP printer; Windows adapters import cleanly on Linux/macOS (skip with a clear marker).

**T14 Print actions end-to-end.** Print through the queue; retry only when `bytes_sent == 0`; failure after bytes sent → `UNKNOWN`; crash mid-print → `UNKNOWN`. · Depends: T07, T13 · Done when: 100 consecutive prints with no duplicates or losses (fake adapter); offline printer → `FAILED` + alert with zero bytes sent.

## Track C — Extension (Phases 2 and 4, against the fake page)

**T15 `selector_engine.js`.** Strategy runner (§8.5 model: `scope→css→filter→pick→extract→transform→validate`, `optional`, strategy-index stats). Classic script, global export, Node-testable. · Depends: T01 · Done when: `node:test` suites against the synthetic fixtures; `profile_key` and URL helpers drop all query params except `comment_id`; locale-independent fallbacks tested by deleting the `aria-label`; **profile approval check: any needed `PENDING_*` entry → `SELECTOR_PROFILE_NOT_APPROVED`** (Rule 27).

**T16 Fake Facebook page (`tests/fake_facebook/`).** Static page + small script that reproduces the **recorded behavior** (§0.3): virtualized feed (`data-virtualized`), action row (Send message / See response / Hide / Reply / Unpin on the Page's own comment), the private-reply dialog with the **loading skeleton → loaded → layout shift**, disabled/enabled Send, ~3.7 s `Sending…`, auto-close and flip to `See response`; switchable failure modes (error shown, dialog stays, wrong-person dialog, blocked dialog, never-closes). Obfuscated-class DOM like the real one. **Its dialog DOM is the fake's own; B2.** · Depends: T15 · Done when: documented URL parameters switch each mode; a README explains it is NOT the real DOM.

**T17 `background.js` + `observer.js`.** WS + ping/pong 20 s, backoff, leader election, SPA navigation guard, offline buffer (5,000 events / 4 MB, `dropped_count`), heartbeat, wrapper stamping, snapshot, edit/delete/`dm_state` updates, settle ≤1.5 s for the permalink only (§8). · Depends: T06, T09, T16 · Done when: Phase 2 exit criteria on the fake page: recall ≥ 99% on a scripted 15-min feed; 5 reloads → 0 lost / 0 duplicates; hub down 60 s → ordered replay with 0 loss; second tab refused; navigating to another video ends the stream with a prompt; broken selectors raise `SELECTORS_BROKEN` within 30 s.

**T18 `dm_worker.js`.** Strict protocol §6.3 ①–⑩ with the **dialog ready gate + 300 ms layout settle** (Rule 26), click-safety assertions, scoped clicks, never-click tripwire that throws, input method behind one swappable function (**B2**: the real typing method is decided in Phase 0; implement for the fake's `textarea` and a contenteditable variant, read back, compare). · Depends: T08, T16, T17 · Done when: on the fake page — 20/20 delivered or correctly classified; killed tab after checkpoint → `UNKNOWN`; pause mid-DM per §6.5; a test proves clicks on `Hide`/`Reply`/`Go back to comment`/menus throw; wrong-person dialog closed without sending; identity check never runs against the skeleton even when it lasts 8 s; `UNKNOWN` later flipped to `See response` reconciles to `DONE`; refuses to run on the real profile while pending selectors exist.

## Track D — Integration and packaging (Phases 5–6)

**T19 Bind Print + DM.** Bound jobs, `PARTIAL`/`UNKNOWN` display, alert collapsing, diagnostics bundle. · Depends: T11, T14, T18 · Done when: a bound job with a failing DM → `PARTIAL`, shown clearly; cancel during countdown cancels both.

**T20 Packaging and ops.** Installer (PyInstaller or equivalent), auto-start, first-run token under `%APPDATA%\comment-hub\`, DB backup on start (keep 7), log rotation, README (single worker, English UI, disable Memory Saver for facebook.com). · Depends: T19 · Done when: a non-developer can install and run a fake-page test stream from the README alone.

## Operator-run (not for the implementer)
**O1 Phase 0a/0b live spike (§11)** · **O2 supply fixtures and dialog captures (`tests/fixtures/README.md`)** · **O3 printer details and receipt layout** · **O4 Phase 0 sign-off → flip the selector profile to approved and `dm_enabled=true`.**
