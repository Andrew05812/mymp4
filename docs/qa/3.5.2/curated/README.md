# 3.5.2 — curated QA evidence

Raw session output (full screenshots, video, traces) lives on the server
under `docs/qa/3.5.2/` (git-ignored); this directory holds the evidence
subset.

- `c1c2/` — C1 quick-add (11/11) and C2 pause/resume (10/10) E2E:
  01-sources (listbar «+», pause buttons), 02-c1-empty-ref (inline error),
  03-c1-not-in-dialogs (honest toast), 04-c1-added (new source from
  dialogs), 05-c2-paused (badge «до HH:MM»), 06-c2-indefinite (badge «∞»).
- `d6/` — D6 fix: duplicate category name rejected (create + rename).
- `c3c4/` — C3-C6 E2E (20/20): 01 backup pane (copy list, "Restore",
  "Data", "Queue", "Recent operations"), 02 restore confirm, 03 restore
  plan (safety copy + operator steps + rollback), 04 imported category,
  05 audit log.
- `baseline/` — visual sweep 219/219: sources tab at 320/390/768 px
  (new listbar buttons fit) + report.json.

Full suite numbers: see `../iterations.md` and `../functionality-map.md`.
