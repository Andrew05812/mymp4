# UX Audit — the «Топики» tab (daily-user lens)

Audited in a real browser (Playwright/Chromium) at 320/360/390/430/768/1024/1280/
1440/1920 px, light + dark, as a routine operator would.

## First open (empty state)

- Clear heading **«Топики»** + a refresh button.
- A **routing-mode pill** (default «режим: legacy (одна цель)») + a one-line
  explanation of legacy vs Topics — so the operator knows they are safe by default.
- Two primary actions: **«＋ Новый топик»** and **«Включить режим Топиков»**.
- Honest empty state: «Топиков пока нет. Создайте первый…».

## Creating a Topic

- The form opens inline (no dead-end modal). Fields: name (required), chat id,
  forum topic id, priority, source ids, category ids, the six content-type
  checkboxes (default-on = inherit), numeric filters, include/exclude keywords,
  keyword mode, caption mode + template, and an «Включён» toggle.
- Labels are in Russian; helpers clarify "пусто = все" / "пусто = цель по
  умолчанию".
- On success a toast «Топик создан» + the card appears immediately.
- The card shows name, enabled pill, priority, destination (`→ chat / #topic`),
  scope, and **content-type badges** (allowed types highlighted) — an at-a-glance
  summary of "what this Topic takes".

## Editing / toggling / deleting

- «✎ Изменить» re-opens the form prefilled.
- «⏻ Вкл/Выкл» toggles enable/disable without losing configuration.
- «🗑 Удалить» asks for confirmation and explicitly reassures that history is not
  touched.

## Preview

- «👁 Предпросмотр» opens a small panel: pick a content type + optional text,
  click «Проверить» → the app answers «✓ примет этот контент» / «✗ не примет:
  <reason>» and shows the **exact caption that would be sent**. This is the same
  `evaluate()`/`apply_caption()` as the send path, so the operator can trust it.

## Loading / errors / responsive

- The pane uses the standard skeleton + error-retry state (like other tabs).
- At `≤380px` the bottom tab bar now **scrolls horizontally** with ≥44px tab
  hit areas (a 10th tab was added); on wider screens the layout is unchanged.
- Verified **0 horizontal-overflow offenders, 0 touch-target violations,
  0 overlapping controls, 0 console errors** across the 9×2 sweep.

## Known rough edges (honest, see `known-limitations.md`)

- The create/edit form is a single vertical list; on very small screens it is
  long (functional, not cramped). A grouped/sectioned form is a future polish.
- `source_ids`/`category_ids` are entered as **id lists** (e.g. `12, 34`), not
  as a name picker — consistent with how the app references sources today, but
  less friendly than a dropdown.
