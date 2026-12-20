-- REFERENCE ONLY. The source of truth is the Alembic migration (T03). Keep them identical.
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
CREATE TRIGGER comments_ai AFTER INSERT ON comments BEGIN
  INSERT INTO comments_fts(rowid, text, author_name) VALUES (new.id, new.text, new.author_name);
END;
CREATE TRIGGER comments_ad AFTER DELETE ON comments BEGIN
  INSERT INTO comments_fts(comments_fts, rowid, text, author_name)
  VALUES ('delete', old.id, old.text, old.author_name);
END;
CREATE TRIGGER comments_au AFTER UPDATE OF id, text, author_name ON comments BEGIN
  INSERT INTO comments_fts(comments_fts, rowid, text, author_name)
  VALUES ('delete', old.id, old.text, old.author_name);
  INSERT INTO comments_fts(rowid, text, author_name) VALUES (new.id, new.text, new.author_name);
END;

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
