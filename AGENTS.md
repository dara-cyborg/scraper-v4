# AGENTS.md — Comment-to-Print & DM Hub

Local-first tool for one operator: captures comments on a Facebook Page live video, prints chosen ones on a 58 mm thermal printer (Khmer / English / Chinese), and sends the buyer a private reply (DM) through Facebook's native "Send message" dialog via a Chrome/Edge MV3 extension.

## Read first, in this order
1. `docs/BLUEPRINT.md` — the spec. §16 (Golden Rules) and §18 (decisions, blocked inputs) are mandatory.
2. `docs/TASKS.md` — ordered tickets with acceptance criteria. Work top to bottom; one ticket per PR/commit series.
3. `extension/selectors.json` — the only place selectors live. `docs/schema.reference.sql` — reference schema.

## Commands
- `make setup` — create venv, install backend + dev deps, `npm ci` for extension tests.
- `make check` — ruff, mypy (core), pytest, node tests. **Must be green before a ticket is done.**
- `make run` — hub on `127.0.0.1:8000` (single uvicorn worker).
- `make e2e` — Playwright against `tests/fake_facebook/` (never real Facebook).

## Hard rules (short form; the blueprint's §16 is authoritative)
- **Never contact Facebook** in code, tests, or tooling. All DM/capture work runs against `tests/fake_facebook/` and fixtures.
- **Never invent a selector.** Entries marked `PENDING_DOM_CAPTURE` / `PENDING_PHASE0` stay pending. The real profile fails closed (Rule 27); only the fake page's own DOM may be coded against.
- Selectors live only in `extension/selectors.json`. **Never select by CSS class** (obfuscated).
- State changes only through `core/job_state.py` (compare-and-set SQL, job recompute in the same transaction). No side effects in API routes.
- DMs are **at-most-once**: no checkpoint, no Send; after the checkpoint never auto-retry (G4, Rules 8–9).
- A timestamp or video offset is never a detection, identity, or fingerprint signal (Rule 22).
- Content scripts never call the hub; everything goes through `background.js`.
- No real PII anywhere: fixtures are anonymized; no names/handles/comment text in logs above `DEBUG`; never store raw hrefs, `__cft__`/`__tn__` tokens, or avatar URLs.
- One uvicorn worker, one capture tab. Enforce in code.
- Every adapter/executor ships with a fake; every state-machine change ships with a test.

## When blocked
If a ticket needs something from the blocked register (`docs/BLUEPRINT.md` §18.2, IDs B1–B6): implement against the fake/synthetic stand-in, leave a `TODO(B#)` at the spot, note it in the ticket's PR description, and **continue with the next ticket**. Do not stop, do not guess the real DOM.

## Deviations
If the blueprint is wrong or contradicts itself, do not silently pick. Add an entry to `docs/DECISIONS.md` (what, why, alternative) and implement the safest reading (the one that fails closed and never loses a comment or double-sends a DM).

## Conventions
Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2.0 Core + Alembic, `ruff`, `mypy --strict` on `backend/app/core`. Injectable `Clock`; scheduling fields are unix seconds, `*_at` TEXT columns are UTC ISO-8601. Extension is plain JS, no bundler, content scripts are classic scripts. Dashboard is plain HTML/ES modules, no build step. Full table in blueprint §18.1.
