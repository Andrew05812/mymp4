# Legacy Compatibility & Backwards Compatibility

## The default is the old behaviour

`routing_mode` defaults to **`legacy`** (returned when the setting row is absent).
In legacy mode the processor runs the **exact** 3.9.0 single-target path:

```
rules.resolve(source_id, category_id) → RuleConfig
allowed, reason = resolver.evaluate_message(msg, source_id, category_id)
topic_id = category_topic(category_id)
send to TARGET_CHAT, reply_to = topic_id
```

Topics are **not consulted** in legacy mode. So an operator who upgrades 3.10.0
and does nothing gets **precisely the same delivery behaviour as 3.9.0**.

## Switching to Topics is opt-in

The operator must explicitly `PUT /api/topics/routing-mode {routing_mode:
"topics"}` (or click «Включить режим Топиков»). Until then, nothing changes.
Switching back to `legacy` is equally one call and restores the old behaviour
immediately (no data migration, no back-and-forth of user data).

## Data back-compat

- The `topics` table is new and empty on upgrade → no existing row is read or
  written by legacy code.
- `queue.delivered_dests` is a new nullable column → legacy code neither reads
  nor writes it.
- All existing tables (`sources`, `categories`, `posts`, `post_items`, `sent`,
  `queue`, `events`, `rules`, `accounts`, …) are **untouched** in structure.

## API back-compat

No existing endpoint was removed or had its contract changed. `/api/topics*` is
new. The existing rules endpoints (`/api/rules/*`) are unchanged and remain the
source of truth for legacy-mode routing.

## Frontend back-compat

The «Топики» tab is additive. All existing tabs/flows are unchanged. The only
global CSS change is a narrow-width (`≤380px`) media query that makes the tab
bar horizontally scrollable (needed because a 10th tab was added); on
`>380px` screens the tab bar layout is byte-for-byte unchanged.

## Version bump

`app/__init__.py` → `3.10.0`. `CURRENT_VERSION` (schema) → `10`.
