# 3.7.6 — User Scenarios (E2E checklist)

Verified against the **local fixture** backend with a **fake** Telegram transport.
"PASS" = observed in Playwright / via the API on the fixture. Items that require
**real Telegram** are marked as such and were **not** exercised (no real account,
channel, or session was used).

| # | Scenario | Result (fixture) | Notes |
|---|---|---|---|
| A | App loads, header shows "mymp4 / Telegram подключён / онлайн" | PASS | health `telegram_connected` true (fixture) |
| B | Sources list: channels + groups, category filter, search by name/ID | PASS | search includes the fixed text-search path |
| C | Open a source's posts; see video/photo/link/text/album/document | PASS | all 6 kinds render with caption + source + link |
| D | Album opens as **one** post, 3 items in message-id order | PASS | positions 1,2,3, all photo |
| E | Edit caption (replace/keep/prepend/append + template); preview == applied | PASS | single renderer; deterministic re-render |
| F | Caption edge cases: special chars, HTML-ish, 4k length, remove | PASS | round-trip + remove → empty |
| G | Forward a post (original + custom); album forwarded as a group | PASS (fake transport) | **not** real Telegram — no real send |
| H | Soft-delete a post → hidden from list, media retained | PASS | retention by design (no TTL) |
| I | Error paths: 404 unknown post, 400 no source_id, 422 bad mode | PASS | correct status codes |
| — | Search by text (non-numeric) — the P1 fix | PASS | was 500, now 200; regression test |
| — | Storage: diagnostics + orphan cleanup (preview → run) | PASS | see storage-cleanup.md |
| — | 9-width adaptive (320–1920) | PASS | no horizontal overflow; see visual-qa.md |

**Auth / access lifecycle** — carried over from the 3.7.5 E2E suite (18/18) and
covered by unit tests (lockout ladder 1min→7days over 5 failures, owner bootstrap,
non-owner lockout, media protection). Re-run with the 3.7.6 auth E2E before the
production Phase B gate. Owner gate on `POST /api/storage/clean` is unit-tested.

**Not exercised (honest scope):** real Telegram capture/delivery, a real user
account, real channel posts, and any production-side behavior. These are the
Phase A/B production verification items in `deployment-report.md`.
