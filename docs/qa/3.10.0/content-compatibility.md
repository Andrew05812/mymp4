# Content Compatibility — how a Topic accepts or rejects a post

A Topic's content policy is a **flat projection of `RuleConfig`** (the same
engine the legacy per-source/per-category/global rules use). `null` = inherit
the `RuleConfig` default.

## Content types

| Field | Type |
|---|---|
| `allow_video` | `video` |
| `allow_video_note` | `video_note` |
| `allow_animation` | `animation` (GIF/MP4) |
| `allow_photo` | `photo` |
| `allow_document` | `document` |
| `allow_album` | `album` (media group) |

Decision: the post's classified media type must be allowed by the matching
`allow_*` flag **and** pass the numeric + keyword gates. If the type flag is
`false` (or `null`→default and the default disallows it) → rejected with a
reason like `тип «photo» не разрешён`.

## Numeric gates (applied via `rules.evaluate`)

- `min_duration` / `max_duration` (seconds)
- `min_size` / `max_size` (bytes)
- `min_resolution` / `max_resolution` (max edge, px)

Only the meta the message actually carries is checked (a document without a
duration is not rejected for a missing duration).

## Keyword gates

- `include_keywords` (comma-separated) + `exclude_keywords`
- `keyword_mode`: `any` (match at least one) / `all` (match all)
- `exclude_keywords` always veto when present in the text.

## Caption handling

- `caption_mode`: `none` (drop) / `original` (keep source caption) / `template`
  (render `caption_template` with `{source}`, `{username}`, `{category}`,
  `{date}`, `{time}`, `{text}` variables).
- The **preview** and the **send** both call `rules.apply_caption(cfg, original,
  vars)` — the caption the operator previews is exactly the caption delivered.

## Why "same engine"

`preview_types()` and `preview_caption()` in `app/core/topics.py` build a
`RuleConfig` from the Topic's stored policy and call `rules.evaluate` /
`rules.apply_caption` — the *identical* functions the send path uses. There is
no parallel, hand-rolled rule path that could drift. This is asserted directly
by `tests/test_topics.py` ("preview caption equals send-path caption").
