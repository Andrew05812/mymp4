# MYMP4 3.14.1 — PLAN (product completion & acceptance)

Baseline: local = origin = prod = `2376ee5` (3.14.0, schema v13).
Prep read: `docs/qa/3.13.0/requirements-traceability.md` (real FR-01…FR-11
definitions), editor code (`openEditor` in `static/ui-posts.js`), send path
(`_forward_custom` in `app/api/ops.py`), `post_render.py`, password core/API/UI.

## Prep findings (audit so far)

1. **§2 gap**: `renderAccessPwdBox` shows no action when
   `password_configured:false` — server `/api/auth/set-password` (owner
   identity-gated bootstrap+reset) exists but the UI never offers «Задать
   пароль». Fix: first-set modal (new+confirm, min 8) using the existing
   endpoint; UI E2E (Playwright) for the whole matrix of §2.
2. **§3 entities**: `_forward_custom` sends the caption as plain text —
   original Telegram entities (bold/italic/code/link) are dropped on
   custom-sends even when the caption is unedited. Decision (documented in
   editor-acceptance.md):
   - **Passthrough**: when the final caption text is byte-identical to the
     source message text, pass the source `entities` to
     `send_message/send_file` (primary path already resolves the message;
     secondary path resolves it through the src account). No schema change.
   - **Edited captions remain plain text**: arbitrary user text cannot be
     mapped onto the original entity offsets; introducing a silent markup
     syntax would regress literal `*_` text for existing users. Recorded as
     an explicit, justified limitation + optional future work.
3. **§3 length counter**: UI counts UTF-16 units (`str.length`), the server
   truncates by code points — emoji over-report in the editor counter. Fix:
   count code points in the editor (`Array.from().length`), keep the server
   as the single source of truth.
4. **§6**: the 3.14.0 traceability doc merged/renumbered FRs (FR-01/02 glued,
   queue=FR-03…). The 3.13.0 matrix is authoritative: FR-01 links/nav,
   FR-02 queue, FR-03 albums, FR-04 frames, FR-05 captions, FR-06 preview,
   FR-07 post actions, FR-08 topics/filters, FR-09 catalog, FR-10 password,
   FR-11 multi-account. Fix in 3.14.1 docs (definitions untouched).

## Waves

- **A — password completeness (§2)**: «Задать пароль» UI + reset flow; API
  tests; Playwright UI E2E for set/change/confirm/off/on/revoke/revoke-all
  on a synthetic local instance (never the owner's real lockout).
- **B — editor & entities (§3)**: passthrough implementation + unit/API
  tests (exact-match guard, truncation guard, album first-caption entity,
  edited-caption plain-text honesty); counter code-point fix; editor
  behaviours audited (cancel discards, error keeps modal open, API failure
  retry); `docs/qa/3.14.1/editor-acceptance.md`.
- **C — diagnostics (§4)**: ring buffer (bounded, no secrets) of API
  latency/errors + media stall events; «Диагностика» view in the Монитор
  pane; tests.
- **D — browser trials (§4/§5)**: Playwright suite against a LOCAL server
  with a fake Telegram client: slow network (CDP), in-flight network loss +
  recovery, media abort, tab switch during request, editor reopen, ticket
  expiry, video stall watchdog, seek→new Range request, resume keeps
  position, first byte before full load (server sends progressively; client
  observes), parallel viewers ≤ semaphore. Non-zero exit on any failure.
- **E — traceability (§6)**: corrected FR matrix in
  `docs/qa/3.14.1/requirements-traceability.md`.
- **F — regression + release (§7/§9)**: full pytest (Win+Linux Docker),
  frontend node tests, browser E2E, load checks; bump 3.14.1; WAL-safe
  backup; pre-deploy gate; deploy; prod smoke + workflow E2E; rollback plan.
- **G — reports (§10)**: 7 documents in `docs/qa/3.14.1/`.

## Constraints honored

No infra changes; no production topic routing; no mass sends; no owner
lockout tests (synthetic users only); backward compatible (entities
passthrough is additive, schema untouched); no force-push.

## BLOCKED_OWNER (unchanged)

- Real Telegram Android WebView acceptance + FR-11 block G (2nd reading
  account). Scenario: `docs/qa/3.13.0/android-acceptance.md`.
## Итог (заполнено по завершении 15.12.2026)

Все волны A–G закрыты; релиз 3.14.1 @`6482268` задеплоен и проверен.

- **A (password §2)**: first-set UI + 10 password-проверок browser E2E.
- **B (entities §3)**: `entities_for_send` + 4 transport-пути, 10 pytest.
- **C (diagnostics §4)**: ring buffer + секция «Диагностика клиента».
- **D (browser trials §4/§5)**: `e2e_3141_reliability.py` — 28/28, RC=0,
  включая реальный истёкший тикет (вторая fixture, MEDIA_TICKET_TTL=6).
- **E (traceability §6)**: каноническая нумерация 3.13.0 восстановлена.
- **F (regression §7)**: Windows 591p/2s, Linux EXIT=0, node 48/48.
  Найдено 2 дефекта ТЕСТОВ (фейки/окружение) — исправлены.
- **G (release §9)**: бэкап+гейт, деплой 2376ee5→6482268, healthz ok,
  telegram_connected true, workflow E2E prod 23/23 RC=0.
- Smoke prod: 24–25/26; два отклонения = текущая латентность Telegram
  (TTFB 15–27s равномерно по всей скачке), не регрессия 3.14.1 — разбор в
  final-report.md §3.

Отчёты: `requirements-traceability.md`, `editor-acceptance.md`,
`streaming-acceptance.md`, `miniapp-reliability.md`, `test-evidence.md`,
`final-report.md`.
