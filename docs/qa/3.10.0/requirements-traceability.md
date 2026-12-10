# FR-08 Topics — Requirements Traceability

Maps each FR-08 requirement to the implementation and the evidence that proves it.
Statuses are honest: `VERIFIED-LOCAL` = proven by code + unit/E2E/in-process;
`BLOCKED` = needs a real Telegram surface that is not safely available.

| # | Requirement | Implementation | Evidence | Status |
|---|---|---|---|---|
| R1 | A first-class **Topic** entity (name, destination chat+forum topic, priority, enable) | `topics.Topic`, `TOPICS_SQL`, `db.insert/update/get/list/delete_topic` | `test_topics.py` CRUD; `e2e_393` create/get/list/delete | **VERIFIED-LOCAL** |
| R2 | **CRUD via `/api/topics`** (auth-protected) | `app/api/ops.py` topics endpoints | `e2e_393` 21/21 (incl. 401 no-auth, 409 dup, 404, 400) | **VERIFIED-LOCAL** |
| R3 | **Content-type policies** per Topic (video, video_note, animation, photo, document, album) | `POLICY_FIELDS`, `policy_from/to_dict`, `topic_compatible` | `test_topics.py` preview types; `e2e_393` video-accepted/photo-rejected | **VERIFIED-LOCAL** |
| R4 | **Numeric filters** (min/max duration, size, resolution) | `min_*/max_*` policy fields → `RuleConfig` → `rules.evaluate` | `test_topics.py` (numeric gate) | **VERIFIED-LOCAL** |
| R5 | **Keyword filters** (include/exclude, any/all) | `include/exclude_keywords`, `keyword_mode` | `test_topics.py` (keyword gate) | **VERIFIED-LOCAL** |
| R6 | **Source/category scope** (empty = all) | `source_ids`/`category_ids`, `topic_matches_scope` | `test_topics.py` scope tests; `e2e_393` route-preview | **VERIFIED-LOCAL** |
| R7 | **Routing**: a post may hit several Topics; a concrete destination at most once | `route_topics` + `allowed_destinations` (dedup by `chat:forum`) | `test_topics.py` dedup; `e2e_393` route-preview | **VERIFIED-LOCAL** |
| R8 | **Topic-aware preview using the SAME logic as send** | `preview_types`/`preview_caption` reuse `rules.evaluate`/`apply_caption`; API `/preview` | `test_topics.py` "preview caption == send caption"; `e2e_393` preview | **VERIFIED-LOCAL** |
| R9 | **Back-compat + migration + rollback** (additive, opt-in) | v10 migration; `routing_mode` default `legacy`; legacy path unchanged | `test_migration_upgrade`, `test_375_backup` (version-agnostic); `rollback.md` | **VERIFIED-LOCAL** |
| R10 | **Albums stay whole** (one unit per destination, never per-file) | `_process_topics` fetches album once, `send_album` per destination | `test_topics.py` album-as-unit; code review | **VERIFIED-LOCAL** |
| R11 | **No duplicate delivery** on retry across destinations | `queue.delivered_dests` per-task log | code + unit (`set/get_delivered_dests`) + `test_topics_processor.py` (multi-dest send, duplicate collapse, **retry skips already-delivered**); see `known-limitations.md` | **VERIFIED-LOCAL** (real-TG retry **BLOCKED**) |
| R12 | **UI** to manage Topics + preview | «Топики» tab (`index.html`, `ui-ops.js`) | visual QA 387/0; `topics_visual_check.py` browser flow | **VERIFIED-LOCAL** |
| R13 | **Real Telegram delivery** to forum topics via `send_file(..., reply_to=topic_id)` | `TelegramSink.send_file/send_album` with `reply_to` | — | **BLOCKED** (no safe test channel) |

## Honest bottom line

- Everything that can be proven **without live Telegram** is `VERIFIED-LOCAL`.
- The one capability that genuinely needs a real Telegram forum channel (R13, and
  the real-TG half of R11) is **BLOCKED** — there is no safe test channel/second
  account, and we will not post to production working channels. This is never
  faked: the processor routing *decision* is tested; the actual forum `reply_to`
  send is not exercised against real Telegram.
