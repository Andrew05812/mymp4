# Regression Report — 3.10.0 vs 3.9.0 baseline

## Test matrix

| Suite | 3.9.0 baseline | 3.10.0 | Notes |
|---|---|---|---|
| pytest (Windows) | 345 passed, 1 skipped | **371 passed, 1 skipped** | +19 Topics +7 Topics-processor (multi-dest send/retry/album-intact); migration/backup tests made version-agnostic (still pass) |
| pytest (Linux Docker) | 346 passed | **372 passed, 0 skipped, exit 0** | full-suite re-run 2026-12-10 on `mp4linux-base:latest` (Python 3.12.3), incl. all 7 `test_topics_processor.py` (each verified by name). Both OS collect **372**; the single delta vs Windows is `test_startup_shutdown.py` (POSIX-only signal handler) → skipped on Windows, passed on Linux. Log: [`linux-regression.log`](linux-regression.log) |
| ruff `app/` | clean | **clean** | 10 findings in new code fixed (import order, `X\|None`, f-string, unused var, implicit Optional) |
| Frontend `node --test tests/frontend/` | 19/19 | **19/19** | + `node --check` on all three JS files: OK |
| E2E `e2e_390` (global posts) | ALL PASS | **ALL PASS** | no regression |
| E2E `e2e_391` (FR verification) | ALL PASS | **ALL PASS** | no regression |
| E2E `e2e_392` (navigation) | ALL PASS | **ALL PASS** | no regression |
| **E2E `e2e_393` (Topics, NEW)** | — | **21/21 PASS** | CRUD, preview, routing-mode, auth, 409 dup, 400, history-preservation |
| Visual QA sweep | 351 / 0 / 149 / 0 | **387 / 0 / 167 / 0** | Topics tab added to the sweep |

## What the new coverage proves

- **`tests/test_topics.py` (19):** v10 migration + idempotency; policy
  defaults/round-trip; source/category scope; routing allowed/rejected;
  destination dedup; disabled Topics; album-as-unit; **preview types == `rules.evaluate`**;
  **preview caption == send-path caption**; routing-mode validation; CRUD;
  duplicate-name upsert; delete preserves `sent` history.
- **`e2e_393_topics.py` (21):** the full `/api/topics` contract over HTTP,
  including the no-auth 401, duplicate-name 409, invalid-mode 400, and the
  "deleting a Topic never changes the post count" guarantee.
- **`test_topics_processor.py` (7):** drives the actual `VideoProcessor._process_topics`
  multi-destination **send** path (which the routing-decision + HTTP tests do not
  cover directly): deliver to each unique destination once; collapse duplicate
  destinations to one send; filter when nothing matches; **skip already-delivered
  destinations on a retried task** (`delivered_dests`); disabled Topic not routed;
  **an album is sent ONCE per destination, intact** (one `send_album` per dest, no
  per-file sends — the "keep albums whole" guarantee); and — critically —
  **`legacy` mode ignores Topics** (routes via the 3.9.0 path), proving the
  back-compat guarantee at the processor level.

## No-regression evidence for the changed backend files

The changed backend files are `db.py` (v10 + CRUD), `queue.py`
(`delivered_dests`), `processor.py` (opt-in `_process_topics`), `rules.py`
(`ALL_TYPES`), `app.py` (`topics_provider` wiring), `api/ops.py` (endpoints).
The **entire existing 345-test suite still passes** — including the queue
lifecycle, rules, multi-account (FR-11), auth (FR-10), backup, and the 300-request
concurrency test — confirming the legacy path is unchanged and the additions are
isolated.

## Files changed

```
app/__init__.py            version → 3.10.0
app/core/topics.py         NEW
app/core/schema_v5.py      TOPICS_SQL
app/core/db.py             v10 migration, CURRENT_VERSION=10, Topics CRUD, routing-mode
app/core/rules.py          ALL_TYPES
app/core/queue.py          delivered_dests + get/set helpers (+json)
app/core/processor.py      topics_provider + _process_topics
app.py                     topics_provider wiring
app/api/ops.py             /api/topics* endpoints
index.html                 Топики tab + pane + narrow-width tabbar CSS
static/ui-ops.js           Топики UI + handlers
tests/test_topics.py       NEW (19)
tests/test_migration_upgrade.py  version-agnostic
tests/test_375_backup.py   version-agnostic
tests/e2e/e2e_393_topics.py NEW (21)
tests/test_topics_processor.py   NEW (7) — multi-dest send + retry-skip + album-intact-per-dest + legacy-ignores-topics
tests/e2e/visual_qa.py     topics tab added
tests/e2e/topics_visual_check.py NEW (browser helper)
```
