# Visual QA — 3.10.0

## Sweep

`tests/e2e/visual_qa.py --base http://127.0.0.1:8200 --out qa-artifacts/3100-visual`

- **9 widths:** 320, 360, 390, 430, 768, 1024, 1280, 1440, 1920
- **2 themes:** light, dark
- **9 tabs:** srcs, posts, queue, history, monitor, rules, **topics**, backup,
  accounts (the Topics tab is now part of the standard sweep)

## Result

| Metric | Value |
|---|---|
| Checks | **387** |
| Failed | **0** |
| Shots | **167** |
| Console errors | **0** |

Per-tab assertions (for every width × theme × tab): no horizontal overflow
offenders, no sub-minimum touch targets, no overlapping controls, card actions
on one line, and a rendered list — all green.

## The one fix this run drove

The first sweep (before a CSS fix) had **2 failures**, both at **320px**: adding
the 10th tab shrank the bottom-nav labels below the 30px touch-target minimum
(reported `w:29`). Fix: a `@media (max-width:380px)` rule makes the tab bar
horizontally scrollable with `min-width:44px` tabs on narrow screens (wider
screens unchanged). After the fix the full sweep is **387 / 0 / 167 / 0**.

## Topics-tab screenshots (reviewed)

In `screenshots/`:

- `01-topics-empty-360-light.png` — empty state + legacy-mode pill + actions.
- `02-topics-form-360-light.png` — the create form (filled).
- `03-topics-created-360-light.png` — a created Topic card + «Топик создан» toast.
- `04-topics-preview-360-light.png` — the compatibility preview (✓ примет).
- `05-topics-created-360-dark.png` — dark theme, created Topic.
- `06-topics-1024-light.png` — desktop (1024) layout.

All were visually inspected: content-type badges render, destination + scope
are legible, the tab bar highlights «Топики», and there is no clipping in either
theme.

## Baseline comparison (3.9.0 → 3.10.0)

| | 3.9.0 | 3.10.0 |
|---|---|---|
| Checks | 351 | 387 |
| Failed | 0 | 0 |
| Shots | 149 | 167 |
| Console | 0 | 0 |

The increase is the new Topics tab (9 widths × 2 themes) + a couple of extra
checks — with **zero new failures**.
