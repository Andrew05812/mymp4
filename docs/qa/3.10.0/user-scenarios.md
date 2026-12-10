# User Scenarios (operator's day with Topics)

## S1 — "Send videos over 30s to the Cinemas forum topic, photos to nowhere"
1. Tab **Топики** → «＋ Новый топик».
2. Name `Кино`, Chat ID `<cinema channel>`, Forum Topic ID `<cinema thread>`,
   content types: **видео only** (uncheck the rest), `Мин. длительность = 30`.
3. «Создать» → card appears.
4. «Включить режим Топиков» (confirm). Now matching posts route to that Topic.

## S2 — "One post can land in two Topics"
A long 4K clip with the keyword `премиера` matches Topic `Кино` (video, ≥30s)
**and** Topic `Премиеры` (keyword `премиера`). The post is delivered to **both**
destinations; each destination once. `route-preview` on that post shows both.

## S3 — "Don't double-post on a delivery failure"
Post matches `Кино` and `Архив`. Send to `Кино` succeeds, then a FloodWait hits
before `Архив`. The task retries; `delivered_dests` already lists `Кино`, so the
retry sends **only** `Архив`. The user sees the video in both, never twice in
either.

## S4 — "Preview before I enable it"
Operator opens «Предпросмотр» on a Topic, picks `video` + a sample caption →
sees «✓ примет» + the exact caption that will be sent. No need to enable routing
to sanity-check a policy.

## S5 — "A Topic stops matching"
Operator disables Topic `Кино` (⏻). Existing `posts`/`sent` history is untouched.
New posts no longer route to it. Re-enabling restores routing with no data
change.

## S6 — "Roll back to the old behaviour instantly"
Operator switches `routing_mode` back to `legacy`. Delivery returns to the
single `TARGET_CHAT` + category topic. No data migration; the Topics remain
configured (dormant) until switched back on.

## S7 — "Delete a Topic I no longer need"
«Удалить» → confirmation (explicitly noting history is preserved) → only the
`topics` row is removed.

## S8 — "I have several reading accounts (FR-11) — does Topics work with them?"
Topics scope by **source** (`source_ids`) and **category** — the same source
catalog that multi-account reading populates. A Topic can target specific
sources regardless of which reading account imported them. (Multi-account
reading itself is the FR-11 capability, unchanged here.)
