# MYMP4 3.14.0 — Requirements Traceability (FR-01…FR-11 + new FR-10MGMT)

Baseline: 3.13.0/3.13.1 traceability (`docs/qa/3.13.0/requirements-traceability.md`)
remains the source for the original FR definitions. This document records the
3.14.0 audit pass and the deltas.

Statuses: **VERIFIED** (tests + prod evidence), **PARTIAL** (some sub-features
unproven, listed), **BLOCKED_OWNER** (needs owner actions), **NOT_TESTED**.

## FR-01/FR-02 — Post links & navigation (catalog → post, queue/history → post)

| Item | Status | 3.14.0 evidence |
|---|---|---|
| Catalog post → preview → links | VERIFIED | prod workflow E2E `links_panel`, `preview_open` (23/23, 15.12 post-deploy) |
| Private-source honest fallback text | VERIFIED | prod E2E exact-equality check on «Оригинал: приватный — только в приложении» |
| Queue/history → post nav | VERIFIED | prod E2E `history_legacy_contract`: 50 rows = 25 resolved + 25 legacy, all `[data-gopost]` numeric |
| Album item 1:1 links | VERIFIED | prod E2E album cells matched 1:1 with API `item_links[i]` |

No 3.14.0 changes to this FR; regression-proven.

## FR-03 — Queue lifecycle & delivery safety

| Item | Status | Evidence |
|---|---|---|
| delivery_unknown on ambiguous send | VERIFIED (3.13.0 tests still green) | full suite 581 passed |
| Retry status-guard (409 on non-retryable) | VERIFIED | suite + smoke `queue-tasks endpoint 200` |
| Bulk delete safe/risky contract | VERIFIED | prod E2E bulk affordances + contract check |
| Forward ledger dedup (409 + allow_duplicate) | VERIFIED (unit) | suite |
| `delivery_unknown` idempotency audit | VERIFIED — no change needed | re-audited: retry of a delivery_unknown task re-checks the forward ledger first; duplicate sends are blocked unless allow_duplicate. No defect found in 3.14.0. |

## FR-04 — Albums (>10 items, merge-not-replace)

| Item | Status | Evidence |
|---|---|---|
| Capture merge-not-replace | VERIFIED (unit) | suite |
| >10 items honest warning | VERIFIED (3.13.0 tests) | suite |
| delivered_msg_id per album | VERIFIED (unit) | suite |
| >10 splitting behaviour | NOT CHANGED, DOCUMENTED | albums with >10 items are captured as one post with an honest warning; Telegram-side album limits are a transport constraint. Documented in known-limitations; no regression. |

## FR-05 — Frames (thumbnails)

| Item | Status | Evidence |
|---|---|---|
| Thumb invalidation on caption/media edit | VERIFIED (unit) | suite |
| Server 409 on parallel regen | VERIFIED | smoke: `regen parallel guard (409 or 200/202, no 500)` on prod post 638 |

## FR-06 — Captions (5 modes, per-topic policy, mask/template)

| Item | Status | Evidence |
|---|---|---|
| All 5 modes roundtrip | VERIFIED | prod E2E editor flow + smoke `caption restored` |
| preview == send (ONE renderer) | VERIFIED | prod E2E: browser preview text == server `rendered_caption` (exact equality since 3.13.1 hardening) |
| {date}/{time} real dates | VERIFIED | frontend unit (server lexicon parity) + prod E2E |
| caption_explicit / caption_original | VERIFIED | prod E2E + finally-guard: post 360 left clean (explicit=0, cap==orig) |
| Per-topic policy lexicon | VERIFIED (unit) | suite |

## FR-07 — Preview & forward flow

VERIFIED (prod E2E `forward_flow_preview`). No 3.14.0 changes.

## FR-08 — Topics (CRUD, routing, activity)

| Item | Status | Evidence |
|---|---|---|
| CRUD + preview | VERIFIED | suite + prod E2E topics pane |
| Activity + error history | VERIFIED | smoke `topic activity 200 + shape`, prod E2E `topic-activity` |
| Production routing state preserved | VERIFIED | deploy left both topics `disabled` + legacy routing untouched — no topic config was modified by this release |

## FR-09 — Catalog (search v12, pagination)

| Item | Status | Evidence |
|---|---|---|
| Search 1-char/full-number/Cyrillic | VERIFIED | suite (29 search tests incl. perf guard, now median-of-5) + prod E2E `search 8837` |
| Pagination `#allMore` | VERIFIED | prod E2E |
| Search perf guard | VERIFIED | median 1000-post queries < 75 ms under load; prod p50 2 ms (12.12 baseline, code unchanged) |

## FR-10 — Access & password

| Item | Status | Evidence |
|---|---|---|
| initData verification + allow-list + lockout ladder | VERIFIED | suite `test_374_auth.py`, `test_375_allowlist.py` |
| **3.14.0 FR-10MGMT: owner gate management** | VERIFIED | 12 unit + 6 API tests (real app); prod `GET /api/auth/settings` 200: `{gate_enabled:true, password_configured:true, access_days:7, user_count:1}`; `/api/auth/status` returns `gate_enabled` + owner state |
| Argon2id, no plaintext, no hash to frontend | VERIFIED | unit tests assert hash never in responses; `change_password` compares server-side only |
| Gate-off ≠ public access | VERIFIED | `grant_without_password` re-checks allow-list + lockout; `/api/auth/status` still requires valid initData (`auth.verify()`) |
| Owner lockout protection | VERIFIED | lockout ladder untouched; owner identity never lockable via new endpoints; tested with synthetic users only |
| Revoke single/all-but-owner | VERIFIED | `revoke-others` (confirm required) + unit tests |
| **Real Android Mini App acceptance** | BLOCKED_OWNER | unchanged from 3.13.0 — owner must run via Funnel URL |

## FR-11 — Multi-account

| Item | Status | Evidence |
|---|---|---|
| Per-account import, account-aware media | VERIFIED (unit, 3.13.0) | suite green |
| Queue reassign on account remove | VERIFIED (unit) | suite |
| session_path leak fix | VERIFIED (unit) | suite |
| **Real two-account acceptance (block G)** | BLOCKED_OWNER | owner's 2nd reading account still needed; scenario ready in `docs/qa/3.13.0/android-acceptance.md` |

## 3.14.0 new scope (not FR-numbered)

| Item | Status | Evidence |
|---|---|---|
| Streaming: clean-but-short transfer detection | VERIFIED | `StreamIncomplete` + 4 unit tests; fixture-prefix bug found & fixed |
| Streaming: bounded concurrency (6) + 503 | VERIFIED | unit tests (singleton, release incl. abandoned streams) |
| Streaming: exact multi-chunk content | VERIFIED | 2 new exact-equality tests (never existed before — the fake masked it) |
| Video player: stall watchdog + 1× auto-recovery | PARTIAL | code + syntax + 48/48 frontend tests; the DOM error paths are not exercised in browser E2E (needs a genuinely flaky network) — residual risk, manual Android verification pending with BLOCKED_OWNER acceptance |
| Mini App: online-event refresh of active tab | VERIFIED (code) | logic covered by review; browser E2E confirms no JS errors on load |
| Post editor entities preservation | DOCUMENTED LIMITATION | out of 3.14.0 scope (high regression risk); custom forward remains plain-text (already a known limitation) |

## Test totals (3.14.0)

- Windows pytest: **581 passed, 2 skipped** (baseline 553 + 28 new)
- Linux Docker pytest: **EXIT=0** (authoritative)
- Frontend node: **48/48**
- Prod workflow E2E (15.12, post-deploy): **23/23, RC=0, 0 JS errors**
- Prod smoke (15.12, post-deploy): **26/26**