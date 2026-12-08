# 3.8.0 — Real Telegram Integration QA

This closes the 3.7.6 gap: the 3.7.6 functional audit ran against a **fixture backend
+ fake Telegram transport** (useful for logic, but it does **not** prove the real
Telegram path). This document records what was verified against the **real,
authorized production Telegram session** (read-only diagnostics over the user's own
SSH), what was verified against **code + local tests**, and what was **not**
verified. Real results are kept strictly separate from fixture/fake results.

## Verdict

**The real end-to-end Telegram pipeline is confirmed working on production:**
real channels → capture → content rules → album assembly → real forward to a real
destination chat, with graceful handling of real Telegram failures. This is based on
**live data** in the production DB + the service journal, not a fixture.

## Real-verified (production, read-only, 3.8.0 cycle)

Data inspected directly from `data/data.db` (read-only, `?mode=ro`) on GMKtec K12,
production code `87b62a0`, schema v9, `AUTH_REQUIRED=1`+`AUTH_MULTI_USER=1`.

- **Real capture is live.** 7 real channels captured (real negative `channel_id`s);
  the most recent event was ~44 minutes before the check. No capture stall.
- **Real content mix (53 posts):** video 22, album 18, photo 6, text 4, document 2,
  link 1. So all content types the app supports are actually represented in real
  captured data.
- **Real albums are well-formed.** 18 albums, each a **single** `posts` row (albums
  are one post, not split — as required), grouped by `grouped_id`, items ordered by a
  contiguous 1-based `pos` (1..N). Max album = 7 items.
- **Real content rules applied.** 358 events `filtered` — e.g. a real rule drops
  videos shorter than the 180 s minimum (`detail: длительность 5с меньше минимума
  180с`). So the rules engine is actually acting on real content.
- **Real outbound forwarding CONFIRMED.** 107 queue rows carry a real
  `delivered_msg_id` (the message id returned by Telegram on the destination chat).
  All went to one real supergroup (`-1004202424528`); sample delivered ids 618, 619,
  630, 635, 636, 641. The most recent delivery was **~13 minutes before the check** —
  i.e. real forwards were still happening. (All 107 were videos, matching the
  video-forward use case.)
- **Real Telegram failure handled gracefully.** 6 queue rows dead-lettered with
  `message not found` — a genuine Telegram condition (a source message/media no longer
  resolves, e.g. deleted upstream or an expired `file_id`). The app **dead-letters**
  these instead of retrying forever. This is the correct, bounded behavior for a
  real, unrecoverable Telegram error.
- **`telegram_connected` is accurate.** It is computed from the **primary** Telethon
  client (`tg_client.is_connected()`, `app/api/__init__.py:72`), i.e. the real
  authorized user session — it is **not** derived from the `accounts` table, so a
  non-connected account cannot make it falsely report `connected`.
- **Data integrity (no corruption/orphans):** 0 posts with no items, 0 items with no
  post, 0 posts referencing a missing source, 0 duplicate `(post_id, pos)` keys.

## Real vs. fixture/fake — what each proves

| Check | Method | Proves |
|---|---|---|
| Capture + rules + albums + order | **Real** production DB | The real pipeline produces correct, ordered, well-formed content |
| Real forward to a real chat | **Real** production DB (`delivered_msg_id`) | Outbound forwarding actually delivers to Telegram |
| `telegram_connected` accuracy | **Real** (code + health) | No false "connected" from the account table |
| Album one-post / `pos` order | **Real** + 3.7.6 unit tests | Invariant holds on real data |
| Reconnect / FloodWait / `delivery_unknown` / `ChatWriteForbidden` | **Code + local tests** (see below) | The handling logic is correct (not re-exercised on the live connection) |
| A brand-new controlled real send | **Not performed** | See "Not verified" |

## Not verified (honest)

- **No new controlled real send was made.** Real outbound is evidenced by the 107
  historical real deliveries, but I did not trigger a fresh forward, because there is
  no confirmed dedicated *test* destination and I must not post to user/real channels.
  If a dedicated test destination is provided, a controlled send + the full
  `delivery_unknown` / retry / dedup path can be exercised for real.
- **No real network-drop / reconnect test on the live connection.** Disconnecting the
  live session to prove auto-recovery would interrupt a working production service and
  is not something to do as a test. The reconnect path is instead covered by code
  review + local tests: `app.py` treats an unexpected disconnect as fatal to the run
  (`raise RuntimeError("Telethon disconnected unexpectedly")`, `app.py:357`) and the
  systemd unit restarts the service; Telethon itself handles reconnects within a
  session. A dedicated graceful-reconnect unit/integration test is a candidate add.

## Minor data-quality observations (owner's data — reported, not changed)

These are not code defects, but were seen in the real DB and are worth the owner's
awareness (I did **not** modify them):

1. **Leftover test source** `channel_id=1`, `source_title='SCRATCH-TEST-SOURCE'`
   (1 detected event, 0 posts). Real Telegram channel ids are negative; `channel_id=1`
   is a scratch/test entry. It is harmless (0 posts) but clutters the source list.
   The owner can remove it from the Mini App if it is no longer wanted.
2. **Primary account row** (`id=1`, `@ad4mp4`) has `user_id=NULL`,
   `session_path=NULL`, `is_primary=0`. This is the *expected* pattern for the primary
   account — it rides the app's own session (`session.session`, the real authorized
   user) rather than a per-account session file, and it is identified as the primary by
   id (`DEFAULT_ACCOUNT_ID=1`). It is genuinely connected (`set_primary_client`,
   `app.py:284`), so the "active/connected" state is **correct**, not a false status.
   The only wrinkle is cosmetic: the primary's real user id and the `is_primary` flag
   are not written back to the row, so the UI may not display the primary's real
   Telegram id / a "primary" marker. A small enhancement (write `user_id`/
   `is_primary` for the primary at startup) is noted in `ux-audit.md`/`reliability.md`.

## Method (reproducible, read-only)

All queries ran against `file:data/data.db?mode=ro` via the project's own
`.venv/bin/python` on the server; nothing was written. Key queries: content mix
(`posts.kind`), album shape (`post_items` grouped by `post_id`, `pos` contiguity +
`grouped_id`), real deliveries (`queue.delivered_msg_id IS NOT NULL` grouped by
`destination`/`media_type`), dead-letters (`queue.status='dead_letter'` +
`last_error`), and the source/account rows.
