# AI Video Analysis — Feasibility Research (Этап G)

Status: **research + local CPU benchmark**, not wired into production. All
AI features stay **off by default**. No user video is sent to any external
provider without explicit consent and a documented data-policy.

## 1. Host resources (measured on GMKtec K12, `mysw`)

- CPU: AMD Ryzen 7 5700U, **16 threads**, load ~0.1 (idle)
- RAM: **28 GiB** total, ~26 GiB available (no NVIDIA GPU; CPU-only)
- Disk: 914 GiB total, ~845 GiB free
- Network: Telegram (MTProxy) and Tailscale work; PyPI over pip timed out
  repeatedly in this session (could not install torch/whisper).

## 2. Local CPU benchmark (measured, no GPU)

Using a static ffmpeg build (`imageio_ffmpeg` in the venv) + Pillow:

| Operation | Result |
|---|---|
| Generate 12s 640x360 clip (x264, ultrafast) | 0.11 s |
| Extract 1 frame/s, 12 frames @640x360 | ~3 ms/frame |
| Extract 2 frame/s, 24 frames @480x270 | ~2 ms/frame |
| Naive scene-detection proxy (60 frames, 120x68) | ~0.8 ms/frame |

Frame extraction and simple scene-cut detection are **computationally
trivial** on this CPU. The heavy steps are speech-to-text and any
vision-language description model.

## 3. Missing tooling (today)

- `ffmpeg` system binary: not installed (only the venv `imageio_ffmpeg` shim)
- `torch`, `whisper`/`faster-whisper`, `transformers`, `opencv`, `numpy`: not
  installed; pip install timed out (PyPI unreachable from this session).
- No OpenAI/cloud API key configured.

## 4. Approaches

### A. Local CPU
Feasible for: frame extraction, scene detection, thumbnail/mosaic, and
small-model ASR (e.g. `faster-whisper` tiny/base). A full vision-language
description model on CPU would be slow (seconds to minutes per clip) and
would contend with the forwarding worker for the 16 threads. Blocked today
only by the pip/PyPI timeout, not by hardware.

### B. External AI API
Fast and accurate, but sends user media to a third party. Requires: explicit
feature toggle, a configured provider + key, a documented data-processing
policy, cost controls (per-minute billing) and a per-video size cap.

### C. Hybrid (recommended)
1. Local ffmpeg: extract sparse frames (e.g. 1/3s), build scenes, thumbnails.
2. Local ASR (faster-whisper tiny/small) for speech and spoken-chapter hints.
3. Optional external vision API only for selected scene frames (not the whole
   video) under an explicit opt-in and per-frame budget.
4. Local merge -> title, neutral description, keywords, chapter list.

This bounds external exposure and cost while keeping quality usable.

## 5. Clickable Telegram timecodes (verified)

Telegram natively turns plain timestamps in a video's caption into
click-to-seek links (no markup required):

- Formats: `0:45`, `12:30`, `1:05:40` (m:ss and h:mm:ss)
- Tapping opens the video and moves the playhead to that second
- A chapter list (one timecode per line) becomes a jump index
- Supported across official Telegram clients; long-standing since 2019

So **chapters as text lines in the caption of the forwarded video** are
natively clickable - no custom `?t=` deep links, own player, or extra buttons
needed for the common case. A `t.me/<username>/<msg_id>?t=<seconds>` deep link
is also valid for sharing a moment of a video message.

Caveat: timecodes only become links when they sit in the **same message as
the video**. The caption pipeline must keep a mode that preserves/augments
the caption for chapters.

## 6. Recommended architecture (off by default)

```
feature flags (settings): ai_enabled, ai_description, ai_chapters,
  ai_provider, ai_mode, ai_language, ai_confidence  (all default off)

pipeline (only when enabled and configured):
  enqueue -> local ffmpeg frames+scenes -> ASR (if local provider)
  -> [optional] external vision on scene frames (opt-in)
  -> merge -> {title, description, keywords, chapters[]}
  -> render chapters as caption timecode lines
  -> deliver; record ai.analysis event with provider+confidence
```

Confidence below threshold -> mark as "описание сгенерировано автоматически,
точность не подтверждена". No identity/personal inference about people.

## 7. Next steps / blockers

- Re-try installing `faster-whisper` + small model when PyPI is reachable
  (server network/allow-list may need adjustment), measure real ASR latency
  on a sample clip.
- Decide external-provider policy and budget before enabling any cloud
  option; obtain explicit user consent for sending media.
- Build a standalone prototype script and test on one owned sample before any
  production integration.
- Keep AI analysis off by default; never let one analysis block normal
  forwarding (run with a separate bounded worker and priority).
