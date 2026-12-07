# 3.7.6 — QA Report

Scope: full functional + UX audit of the mymp4 Mini App (3.7.3→3.7.5 baseline
already solid), the §9 storage/cleanup feature, and regression. Testing ran on a
local fixture backend (`fixture_app.py`) with a **fake** Telegram transport —
nothing here exercised real Telegram, a real account, or the production server.

## P1 — caption-text search returned HTTP 500 (FIXED)

**Symptom.** Any non-numeric search query in the posts list (e.g. `q=Смешное`)
returned `500` — *sqlite3.ProgrammingError: Incorrect number of bindings
supplied*.

**Root cause.** In `app/core/posts.py`, `list_for_source()` always appended the
`OR p.origin_msg_id = ?` placeholder to the `WHERE`, but only bound its argument
when `q` was numeric. A text query produced a SQL string with one more `?` than
there were bound values.

**Fix.** The `origin_msg_id` placeholder is now added **only** when `q` is
numeric; text queries filter on `caption LIKE` alone.

**Regression test.** `tests/test_posts.py::test_list_for_source_q_text_no_binding_error`
(text search matches by caption, numeric `q` matches `origin_msg_id`, no-match
returns empty — no error).

## P2 — SIGTERM handler threw on every restart (FIXED, found in post-deploy soak)

**Symptom.** On production restarts, the journal showed
`TypeError: main.<locals>._on_signal() missing 1 required positional argument: 'sig'`
— the in-process graceful-shutdown handler was raising instead of running, so its
intent (flush pending albums, close secondary clients, record `SVC_STOP`) was
skipped. Not fatal (uvicorn still shut the process down) but it defeated the
handler's stated purpose on every SIGTERM.

**Root cause.** `app.py` registered the handler via
`loop.add_signal_handler(sig, _on_signal)` **without passing the signal**. asyncio
invokes the callback with the args it was registered with, so `_on_signal(sig)`
was called with no arguments → `TypeError`. (The pattern uvicorn itself uses is
`add_signal_handler(sig, callback, sig, ...)`, i.e. pass the signal through.)

**Fix.** Pass the signal: `loop.add_signal_handler(sig, _on_signal, sig)`.

**Regression test.** `tests/test_startup_shutdown.py::test_sigterm_graceful_shutdown_linux`
(POSIX-only): starts the real `app.py`, sends SIGTERM, asserts the handler ran
**cleanly (no `TypeError`)** and the graceful shutdown completed. Verified in
Docker Linux 24.04: **fails** on the old code with the exact production error,
**passes** on the fix. Verified in production: after redeploy, restarts log
`received 15, stopping cleanly` → `graceful shutdown complete` with **0**
TypeErrors.

## P3 — missing/unavailable media showed a broken placeholder (FIXED)

A post item whose cached media was absent (e.g. not yet fetched, or cleaned)
rendered a **broken-image** glyph at 320px. Now it renders a dimmed placeholder
with an explicit **"недоступно"** label (`.ph.unavailable`), which is honest
about the state instead of implying a render error.

## P3 — bottom nav labels cramped at 320px (FIXED)

The 8-tab bottom bar's text labels touched at ≤320px. Tightened the label
font/letter-spacing in the `≤380px` breakpoint. Icons remain the primary target;
all tabs stay reachable with no horizontal scroll at any of the 9 tested widths.

## Storage / cleanup (§9) — NEW

See `storage-cleanup.md`. Summary: read-only disk diagnostics + **safe,
idempotent, orphan-only** cleanup. User media is **never** TTL-deleted — a file
is removable only if it no longer maps to a live post item. This also fixes the
production finding of 71 unbounded `restore-safety-*.db` files (now self-pruned
to the newest 5).

## What was NOT a bug (investigated, no change)

- **Modal overlap in full-page screenshots.** Measured bounding boxes of every
  fixed-position modal across tab switches: modals are `position:fixed`, so a
  full-page capture paints them at the scroll offset they had when opened — a
  **screenshot artifact**, not a layout defect. In-viewport (non-full-page)
  screenshots show a single, correctly-stacked modal. No change.

## Functional verification (fixture, 28/28 PASS)

Content types (video/photo/link/text/album/document) all render with
`rendered_caption` + source + link; album is 3 items ordered 1,2,3 (all photo);
captions round-trip special chars, long (4k) text, and `remove`; rendering is
deterministic (single renderer, so preview == applied); filter by kind; text and
numeric search; forward (original + custom, album forwarded as a group); soft
delete hides from list (media retained); error paths (404/400/422) correct.

## Regression

- **pytest:** **318 tests** — 317 pass on Windows + the SIGTERM test (which runs
  on Linux/Docker, where the signal path is exercised). All green.
- **ruff:** `app/` clean. (A few pre-existing import-order hints in `tests/` —
  out of scope; my new/edited files are clean.)
- **JS/HTML syntax:** `node --check` clean on all `static/ui-*.js`; inline
  `<script>` blocks parse.
- **Linux/Ubuntu 24.04 (Docker):** 12/12 — real `app.py` entrypoint, v→v9
  migration, SIGTERM graceful shutdown, FFmpeg frame generation, Unicode path,
  Telethon 1.45.0 API surface.
- **Browser E2E (fixture):** functional 28/28, storage clean flow
  (report → confirm → orphans removed), 9-width adaptive (no overflow).
