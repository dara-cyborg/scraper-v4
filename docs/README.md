# Comment Hub

The local FastAPI hub serves the dashboard and accepts capture events.
The print worker runs with the hub. The browser extension is still under development.

Use Python 3.12, GNU Make and Node.js 22.14+ with npm. Run from the repository root.

- `make setup` creates .venv and installs Python and Node dependencies.
- `make check` runs Ruff, strict mypy on the core, pytest and Node tests.
- `make run` starts one worker. Open http://127.0.0.1:8000/ and enter the token
  from auth.token. Stop the server with Ctrl+C.
- `make e2e` runs the Playwright dashboard workflow against synthetic events
  and fake workers in an isolated hub on loopback port 18764. Install the
  matching browser with `npx playwright install chromium` or set HUB_TEST_CHROMIUM
  to a local Chromium executable. Never run tests against Facebook.

On Windows, setup prefers a local .tools/python CPython 3.12 installation and falls back to the Python launcher. To select a different
3.12 interpreter use `make setup PYTHON=path/to/python.exe`. No shell activation
is required. On this workstation the local GNU Make executable can be called
from PowerShell as `.tools/gnu/bin/make.exe check`.

Future operator setup requires the English UI and an exception for the capture
tab in browser Memory Saver. Keep real messaging disabled pending Phase 0 approval.

## Configuration

Environment variables override the root .env file. See .env.example for keys.
Without overrides the hub binds to 127.0.0.1 on port 8000. An empty HUB_AUTH_TOKEN
generates a private auth.token under HUB_DATA_DIR on first startup. The default
directory is %APPDATA%/comment-hub on Windows and ./data elsewhere. Copying the
example explicitly selects ./data. Keep the token private.

## Capture API

Send JSON with `schema_version: 1` to POST routes under `/api/v1`. Supply
`X-Hub-Token`, an allowed Origin and a loopback Host with the configured port.
See tests/contract/test_capture.py for synthetic requests using ASGI in memory.

* `/streams:attach` returns stream_id and session_id. Pass previous_session_id
  on same-tab reload. Use takeover only on explicit operator choice.
* `/streams/{id}/heartbeat` and `/streams/{id}/end` require session_id.
  Heartbeat currently records server receipt time. Health scoring comes in T10.
* `/events/comments` takes the blueprint section 7 event plus the observed post_id
  as a decimal string. A new comment returns 201 and a known one returns 200.
* `/events/comments:batch` takes an events array of up to 5,000 live events.
  Inspect each ordered result for its status. Invalid request shapes reject
  the entire batch before processing.
* `/streams/{id}/snapshot` takes session_id, post_id and ordered events.
  It returns inserted and known counts.
* `/events/comments:update` takes stream_id, session_id, post_id, local comment_id
  and any of edited_text, deleted, external_comment_id or dm_state.

## Local database

Startup acquires an exclusive SQLite lock on hub.lock in HUB_DATA_DIR. Only
one hub can hold it. The file can remain after exit and should be left alone.
The hub backs up an existing hub.db before applying Alembic migrations.
It rotates seven slots named hub-backup-0.db through hub-backup-6.db.
Treat backups as private copies of the live data.

The initial migration is backend/migrations/versions/0001_initial.py and its
companion SQL file. Keep both together. Add future changes as new revisions
and update docs/schema.reference.sql for the schema comparison test.

Database.write runs a synchronous callback inside BEGIN IMMEDIATE on the
shared writer. Finish all queries inside the callback and return materialized
values. Cancellation after the callback starts can still leave a committed
write. Use the operation's idempotency key when retrying. Database.read uses
a separate read-only snapshot.

## Queue controls

The authenticated POST routes under /api/v1 accept schema_version 1.
Use /comments/{id}/trigger with do_print, do_dm and a unique idempotency_key
per operator intent. Reuse that key for retries. Use /jobs/{id}/cancel or
/actions/{id}/cancel with a version-only body. Both return cancelled and
not_cancelled ID lists. The same version-only body works for /pause and /resume.

The scheduler runs every 200 ms. It makes work eligible for workers without
performing external operations. The print worker renders each saved ticket,
checks eligibility again, then claims it immediately before dispatch.
HTTP DM triggers remain disabled pending Phase 0.
Tests inject synthetic DM intents and never send messages.

## DM protocol tests

The in-process tests in tests/contract/test_dm.py override the disabled DM
dependency and use FakeDMWorker with an HTTPX ASGI transport. Its synthetic
send only appends an action ID to a list. The normal hub returns 204 for
/dm/claim and refuses DM triggers and checkpoints pending Phase 0.

All requests include schema_version 1. Claim uses stream_id, session_id and
worker_id. Under /actions/{id}, renew, release, checkpoint and ack require
lease_token. Checkpoint also requires the original stream_id, session_id and
stage about_to_send. A failed checkpoint must abort the attempt.

A sent_confirmed ack requires evidence with both dialog_closed and
see_response true. Missing confirmation leaves the action UNKNOWN. An
explicit SEND_FAILED or BLOCKED_BY_PLATFORM failure after the checkpoint
is terminal. No post-checkpoint outcome automatically retries. An operator
can resolve UNKNOWN with decision mark_sent or mark_not_sent at /resolve.


## Authentication and live updates

Use the configured loopback Host and an allowed Origin. The extension uses
X-Hub-Token. For a dashboard session, POST schema_version 1 and token to
/api/v1/auth/login from the same origin. The HttpOnly, SameSite=Strict
cookie expires when the browser session ends or the hub restarts.
Include X-Hub-Client: dashboard on cookie-authenticated mutations.

Connect to /api/v1/ws and send the first JSON frame within five seconds.
Use {"type":"auth","client":"dashboard"} with the dashboard cookie, or
{"type":"auth","token":"<hub token>"} from the extension. Never put the
token in a URL. Invalid authentication closes the socket with code 1008.

Notifications carry v, type, ts (UTC), server_time (Unix seconds), and data.
They are transient. Reload current state after reconnecting, including after
a slow consumer disconnect (1013). A POST to /api/v1/comments/{id}/preflight
with schema_version 1 requests a check and returns a correlation ID. It does
not authorize a send. stream.health currently reports lifecycle and heartbeat
changes. Detailed health classification is scheduled for T10.

## Health and maintenance

Heartbeat selector_stats maps field names to per-interval strategy counts.
Index "0" is primary. The hub evaluates fallback rates over five minutes.
Use Unix seconds for last_comment_seen_at. The optional sort_newest flag
is synthetic pending B4. A hidden tab uses stall_warn_sec as its warning
threshold. The heartbeat response and stream.health events report state.

GET /api/v1/settings returns effective preferences. PUT accepts schema_version
1 and a settings object containing only changed preferences. Use GET /alerts
under the same prefix to page through alerts and POST /alerts/{id}/ack with
schema_version 1 to acknowledge one.

Retention runs at startup and every 24 hours. POST /api/v1/admin/purge applies
the same rule immediately. Zero retention days disables cleanup. Only ended
streams older than the retention period qualify. Pending, claimed, uncertain
or recently finished work protects the entire stream. Backup files rotate
separately. GET /api/v1/admin/export returns private CSV data. Keep this file
local. GET /api/v1/admin/diagnostics returns aggregate counts and pause state
without raw logs, tokens, settings values or comment content.

## Thermal rendering

Restart the hub after setup and choose Settings > Test sheet. The preview uses
the same 384-pixel one-bit Pillow raster as the receipt renderer. No printer
is contacted. The default layout is backend/app/printing/ticket_layout.json.
The sample strings are synthetic until B1. Reader approval and physical width,
feed and cut calibration remain pending B5.

The bundled variable fonts come from Google Fonts under the accompanying OFL
licenses in backend/fonts. On Windows x64, make setup installs the checksum-
verified MSYS2 FriBidi runtime into the virtual environment for Pillow Raqm.
See https://packages.msys2.org/packages/mingw-w64-x86_64-fribidi for provenance.
The golden tests compare sizes and exact pixel hashes of the receipt and test
sheet. Review both visually before changing the rendering dependency pins.

## Printer adapters

The TCP and Windows RAW adapters use ESC/POS raster strips of at most 128
rows. Feed and cut default to off. Windows GDI uses the driver's native
printable area. Queue and hardware calibration are pending B5. Without a
configured default printer, Print creates a 58 mm preview. Open the Preview
badge on the comment or View receipt in recent activity. Preview counts are
separate from physical prints.

Each job retains the original ticket and printer settings. A confirmed
zero-byte failure gets one retry after five seconds. A second failure raises
an alert. Partial or uncertain output and interrupted claims become UNKNOWN.
Check the physical output before deliberately starting another print.

POST /api/v1/printers/html_preview/test with schema_version 1 and
Accept: text/html for a self-contained 58 mm HTML proof. The dashboard
continues to request the one-bit PNG. Neither path contacts a printer.
