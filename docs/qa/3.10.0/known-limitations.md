# Known Limitations — 3.10.0 (honest)

1. **Real-TG forum delivery is BLOCKED (not fakeable).** The routing *decision*
   and all plumbing are unit/E2E-tested, but actually sending to a real forum
   channel with `reply_to=topic_id` was **not** exercised against real Telegram
   (no safe test channel / second account; we do not post to production working
   channels). Status: `VERIFIED-LOCAL` for the feature, `BLOCKED` for the
   real-TG send. See `real-telegram-acceptance.md`.

2. **Multi-destination retry = at-most-once per destination, bounded.**
   `delivered_dests` prevents re-sending to a destination that already got the
   post. But "success" is the local send acknowledgement; Telegram's own
   at-least-onse delivery + the app's existing `delivery_unknown`/verify flow
   still apply exactly as in 3.9.0. We do not over-claim exactly-once at the
   Telegram layer.

3. **Source/category scope uses ids, not a picker.** The UI takes `source_ids`
   / `category_ids` as comma-separated integer ids (consistent with how the app
   references sources today). A name-based dropdown would be friendlier but is
   not implemented.

4. **The create/edit form is a single long list.** Functional and reviewed at all
   widths, but not yet grouped into sections (content types / filters / caption).
   Purely cosmetic; a future polish.

5. **`priority` is a tie-breaker, not a hard filter.** When several Topics match,
   all matching destinations are used (deduped); `priority` only orders the
   decision and breaks destination duplicates. There is no "highest-priority
   wins, stop routing" mode (not required by FR-08 as specified).

6. **No bulk import/export of Topics.** Topics are managed one at a time in the
   UI. (A JSON export/import would be a nice-to-have, not in scope.)

7. **`routing_mode` is global, not per-source.** It's a single switch for the
   whole app. Per-source topic routing would be a larger change; the per-Topic
   `source_ids` scope already gives per-source control *within* topics mode.

8. **Pre-existing data-hygiene item: one legacy `sources` row fails `foreign_key_check` (zero functional impact).** A read-only diagnostic (2026-12-10) on a copy of the pre-deploy backup (`tg-video-20261210-133151.sqlite3`) and on the live DB found exactly **one** violation: `sources` rowid=1 (`channel_id=1, category_id=0, account_id=NULL`), `source_title` **"SCRATCH-TEST-SOURCE"** — a leftover development test source — violates `sources.category_id → categories.id` (there is no category `id=0`; valid ids are 1–4). It is **pre-existing** (identical in the pre-deploy backup), i.e. **not introduced by 3.10.0**. **Impact: none** — the row has **0 posts and 0 queue tasks** (all real sources are the 7 Telegram channel ids), is not an active reading source, `PRAGMA integrity_check` = **ok** (file structurally sound), and `foreign_keys` is `ON` but SQLite does not retro-validate rows that predate a column/FK, so the running app is unaffected (service active, `NRestarts=0`, queue fully processed). **Safe fix (not applied in this diagnostic-only pass — production records were not modified):** in a maintenance window, with a fresh backup, either delete the inert vestigial row (it has **no enforced-FK children** — no table declares an FK → `sources`; the single `events` row referencing `source_id=1` is a `video.detected` test artifact and `events` has no FKs) or, if keeping the row, set `category_id` to a valid id; then re-run `PRAGMA foreign_key_check` to confirm 0 violations.

None of these weaken a 3.9.0 guarantee; they are the current boundaries of the
FR-08 implementation.
