# 3.7.6 — Visual QA

## Main views (light theme, fixture)

All primary tabs render cleanly with **0 console errors** and **0 failed HTTP**
on load: Источники (sources), Очередь, История, Монитор, Правила, Резерв,
Аккаунты, Доступ. Curated screenshots are in `curated/`.

## The "modal overlap" was a screenshot artifact (not a defect)

Full-page captures (`full_page=True`) of pages with `position:fixed` modals paint
each modal at the scroll offset it had when opened, so a stitched full-page image
can appear to show two modals at once. Measured the real bounding boxes: only one
modal is in the live viewport at a time; the "second" copy is the fixed element
re-painted at the top of the stitched canvas. **In-viewport screenshots show a
single, correctly stacked modal. No code change.**

## 9-width adaptive sweep (no horizontal overflow at any width)

Measured `documentElement.scrollWidth` vs `clientWidth` for the main view and an
opened posts modal at each width:

| Width | Main overflow | Posts-modal overflow |
|---|---|---|
| 320 | no | no |
| 360 | no | no |
| 390 | no | no |
| 430 | no | no |
| 768 | no | no |
| 1024 | no | no |
| 1280 | no | no |
| 1440 | no | no |
| 1920 | no | no |

- **320px** (narrowest phone): stats → 2-col grid, categories wrap, source cards
  single-column, action row wraps. Usable. (The 8-tab bar labels are the tightest
  element — tightened in 3.7.6; icons remain the primary targets.)
- **768px** (tablet): comfortable single/two-column flow.
- **1920px** (desktop): content is centered with a max-width, sources in a
  3-column grid, long channel names wrap + truncate correctly.

## Changes made for visual/UX

- Missing media → dimmed **"недоступно"** placeholder (was a broken-image glyph).
- Bottom-nav labels tightened at ≤380px.

## Known visual notes (P3, acceptable)

- At exactly 320px the 8 bottom-nav labels are tight (legible, tappable); at ≥360
  px they have breathing room.
- Full-page screenshots remain misleading for fixed modals (artifact, documented
  above) — use in-viewport shots when reviewing modals.
