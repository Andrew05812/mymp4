# 3.7.6 — Storage Diagnostics & Cleanup (§9)

## Problem

Production `data/` had **71 `restore-safety-*.db` files (~8.5 MB)** accumulating
unboundedly — one snapshot per restore, never pruned. Separately, there was no
way to see disk usage or to reclaim space from files that no longer map to any
content.

## Design principles (agreed)

- **Prevent unbounded accumulation** — do **not** add an aggressive TTL on user
  media. A user's captured media is their data; it is kept.
- **Orphan-only removal.** A file is removable **only** if it no longer
  corresponds to anything the app references. Nothing is deleted by age.
- **Read-only diagnostics** are safe for any allowed user; **cleanup is
  owner-only** and gated (rate-limited), following the existing access-management
  pattern (`@locked` + `_require_owner`, not behind the general `auth_dep`).
- **Preview before action.** The UI shows a dry-run report first, then a confirm
  before any removal.

## What is cleanable (and what is never touched)

| File | Cleanable when | Never touched |
|---|---|---|
| `media-cache/<name>` | its `(post_id, pos)` maps to **no** `post_items` row (orphan) | any file matching a live post item |
| `frames/frame-<id>.jpg` | `id` maps to **no** row in `posts` (orphan) | frames of live posts |
| `restore-safety-*.db` | older than the newest **5** | the newest 5 |
| `data.db`, `data.db-wal`, `session.session` | **never** | always |
| soft-deleted posts' media | **kept** (recoverable) until the row is hard-deleted | — |

`media_cache_name(post_id, pos, media_type)` = `sha1(f"{post_id}-{pos}")[:24]` +
the type's extension. `expected_media_names(conn)` is the set of cache filenames
for all live `post_items`; anything else in `media-cache/` is an orphan.

## Safety

- **Path-escape / symlink protection.** Every candidate is verified to resolve
  **inside** its parent directory before removal; a symlink pointing out is not
  followed and not deleted.
- **Idempotent.** Running cleanup twice removes nothing the second time.
- **Dry-run** returns the report without removing anything.
- WAL backup/restore consistency is preserved (cleanup never touches the DB).

## API

- `GET /api/storage` — any allowed user. Read-only: DB/WAL/frames/media-cache
  sizes + file counts, orphan counts, `restore-safety` count + prunable count,
  and `disk_free` (null where `os.statvfs` is unavailable, e.g. Windows).
- `POST /api/storage/clean` — owner-only, `@locked`.
  `{ "dry_run": true }` → preview; `{ "dry_run": false }` → removes orphans +
  prunes restore-safety, returns what was removed.

## UI

A **"Хранилище"** card in the **Резерв** tab: shows the diagnostics, a
**"Проверить"** (dry-run) button, and an **"Очистить"** button that opens a
confirm showing the exact orphan count. `disk_free` is guarded against `null`
before formatting.

## Tests — `tests/test_storage_cleanup.py` (10)

report counts · orphan-only removal · user-data preservation · idempotent ·
empty/missing dirs · dry-run · restore-safety prune (keep 5) · symlink escape ·
junk files · endpoint owner-gate.

## Browser E2E (fixture)

Seeded 1 orphan media + 1 orphan frame + 7 restore-safety → UI report showed the
orphans → **"Очистить"** (confirm "Удалить 4 осиротевших файла?") → orphans
removed, restore-safety pruned to 5, UI updated to 0. **PASS.**
