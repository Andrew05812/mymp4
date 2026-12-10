# mymp4 3.10.0 — QA & Release Package

**FR-08: a real Topics routing system** — first-class routing destinations with
per-topic content-type policies, source/category scope, numeric filters, keyword
filters, caption handling, a Topic-aware preview that uses the *same* `evaluate()`
as the send path, and a safe, additive, opt-in migration.

## Version / state

| Item | Value |
|---|---|
| Version | **3.10.0** (`app/__init__.py`) |
| Schema | **v10** (v9 → v10: `topics` table + `queue.delivered_dests`; idempotent) |
| Routing mode | `legacy` (default, unchanged behaviour) / `topics` (opt-in) |
| Branch | `feat/3.10.0-topics` (base `main` @ `1958e0e`) |
| Deployed code release | **`5d4a3f7`** (3.10.0 merge) — the running `app/` code |
| Repo HEAD / server working tree | **`5f205b0`** (`origin/main`; server synced via test/docs-only commits, no restart) |

## What shipped

- `app/core/topics.py` — Topic model, policy ⇄ `RuleConfig` conversion, scope
  matching, content compatibility (reuses `rules.evaluate`), routing +
  destination dedup, and preview helpers.
- `app/core/db.py` — v10 migration + Topics CRUD (`list/get/insert/update/
  delete_topic`, `get/set_routing_mode`).
- `app/api/ops.py` — `/api/topics` CRUD + `/api/topics/routing-mode` +
  `/api/topics/{id}/preview` + `/api/topics/route-preview`.
- `app/core/processor.py` — opt-in `topics` routing path (`_process_topics`):
  multi-destination delivery, albums intact, per-destination dedup so a retry
  never re-sends; **legacy path byte-for-byte unchanged** when mode is `legacy`.
- `index.html` + `static/ui-ops.js` — a new **«Топики»** tab: list, create/edit,
  enable/disable, delete, routing-mode switch, and a live compatibility preview.
- Tests: `tests/test_topics.py` (19), `tests/e2e/e2e_393_topics.py` (21), version-
  agnostic migration/backup tests, and the Topics tab added to the visual sweep.

## Headline results (honest)

| Gate | Result |
|---|---|
| pytest (Windows) | **371 passed, 1 skipped** (345 baseline + 19 Topics + 7 Topics-processor + migration/backup updates) |
| pytest (Linux Docker) | **372 passed, 0 skipped** (full re-run 2026-12-10; [`linux-regression.log`](linux-regression.log)) — see `regression-report.md` |
| ruff `app/` | clean |
| Frontend `node --test` | **19/19** |
| Topics E2E (`e2e_393`) | **21/21** |
| Existing E2E (390/391/392) | all **ALL PASS** (no regression) |
| Visual QA | **387 checks / 0 failed / 167 shots / 0 console** (9 widths × 2 themes × 9 tabs) |
| Real-TG delivery | **BLOCKED** (no safe test channel/account) — see `real-telegram-acceptance.md` |

## Doc index (22 files)

| Doc | Purpose |
|---|---|
| `README.md` | this file |
| `requirements-traceability.md` | FR-08 requirement → implementation → evidence |
| `architecture-review.md` | where Topics fits; why additive/opt-in |
| `topics-and-routing.md` | the routing model, scope, dedup, albums |
| `topic-api.md` | every `/api/topics` endpoint + contract |
| `content-compatibility.md` | how a Topic decides accept/reject |
| `migration-report.md` | v9 → v10, idempotency, verification |
| `legacy-compatibility.md` | why `legacy` mode is unchanged; back-compat |
| `telegram-integration.md` | how the send path uses Topics (real-TG surface) |
| `security.md` | auth, validation, no secret exposure, injection |
| `performance-and-concurrency.md` | per-thread SQLite, `@locked`, parallel routing |
| `reliability-and-backups.md` | backup, restore, delivered_dests crash-safety |
| `ux-audit.md` | daily-user audit of the new tab |
| `visual-qa.md` | the 9×2×9 sweep + screenshots |
| `user-scenarios.md` | concrete operator scenarios |
| `regression-report.md` | full test matrix vs 3.9.0 baseline |
| `deployment-report.md` | pre-deploy gate status |
| `known-limitations.md` | honest gaps (incl. real-TG BLOCKED) |
| `rollback.md` | v10 → v9 rollback, data-safe |
| `real-telegram-acceptance.md` | what is/his not real-TG verified |
| `final-report.md` | closing summary + status table |

Screenshots: `screenshots/` (Topics tab, mobile + desktop, light/dark).
