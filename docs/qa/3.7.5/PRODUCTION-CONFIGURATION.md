# mymp4 3.7.5 — Production Configuration (GMKtec K12)

Complete inventory of every environment variable the app reads, its default,
whether it is required, the value for the **3.7.5 release profile**, and what
it controls. Secrets are **not** reproduced here — only variable names. Values
live in `data/` / `.env` on the server.

> **3.7.5 introduces no new environment variable.** The hardened profile is the
> same two lines as 3.7.4 — `AUTH_REQUIRED=1` + `AUTH_MULTI_USER=1`. What changes
> is the *model*: the shared password is no longer the whole story. The real
> per-user access control is an **owner-managed allow-list stored in the
> database** (table `allowed_users`), edited through the Mini App's "Доступ" tab
> (or the `/api/access/users` endpoints). It is **not** a `.env` value and
> **never** a secret — it is data, backed up with the DB.

## Core (required)

| Variable | Default | Required in prod | Release value | Purpose |
|---|---|---|---|---|
| `BOT_TOKEN` | — (no default) | **Yes** | unchanged | Main bot token. The Mini App's `initData` is signed against it. |
| `BOT_TOKENS_EXTRA` | *(empty)* | No | unchanged | Optional comma-separated extra bot tokens. `initData` is validated against any of them. |
| `OWNER_ID` | — (no default) | **Yes** | unchanged | The owner's Telegram `user.id`. Gates the access-management endpoints; is always in the allow-list; when `AUTH_REQUIRED` is off keeps the API owner-only. |
| `TARGET_CHAT` | — (no default) | **Yes** | unchanged | The destination channel/chat for forwarded posts. |
| `API_ID` | `0` (must be >0 for real client) | **Yes** (real transport) | unchanged | Telegram API id (my.telegram.org). |
| `API_HASH` | — (no default) | **Yes** (real transport) | unchanged | Telegram API hash. |

## Telegram transport (MTProxy)

| Variable | Default | Required | Release value | Purpose |
|---|---|---|---|---|
| `TG_WS_PROXY_HOST` | `127.0.0.1` | No | unchanged | Flowseal `tg-ws-proxy` MTProto host. |
| `TG_WS_PROXY_PORT` | `1443` | No | unchanged | MTProto port (1..65535). |
| `TG_WS_PROXY_SECRET` | *(empty)* → falls back to the env file | No | unchanged | MTProxy secret (32 hex, optional `dd` prefix). |
| `TG_WS_PROXY_ENV_FILE` | `~/.config/tg-ws-proxy-test/proxy.env` | No | unchanged | File the secret is read from when `TG_WS_PROXY_SECRET` is unset. |
| `MYMP4_TELEGRAM_CLIENT_FACTORY` | *(empty)* → real MTProxy client | No | **leave empty** | **Test-only seam**: `module:attr` that builds a client. Must be **unset in production**. |

## Auth (the release profile — unchanged from 3.7.4)

| Variable | Default | Release value | Purpose |
|---|---|---|---|
| `AUTH_REQUIRED` | `0` | **`1`** | When `1`, the Mini App gate is **enforced**: a valid `initData`, an allow-list entry, and a non-expired, non-locked per-user grant are required for every data endpoint **and the media endpoints**. When `0`, access is owner-only and there is no gate. |
| `AUTH_MULTI_USER` | `0` | **`1`** | When `1` (and `AUTH_REQUIRED=1`), any Telegram user may *attempt* the WebApp identity; **allow-list membership + the shared password grant** are the access control. When `0`, `enforce_owner` stays active (owner-only) even with auth on. |
| `INIT_DATA_MAX_AGE_SECONDS` | `3600` | unchanged | Maximum age of a Telegram `initData` before it is rejected. |

> **`ENFORCE_OWNER` is derived, not set:** `ENFORCE_OWNER = (not AUTH_MULTI_USER)
> or (not AUTH_REQUIRED)`. In the release profile (`1 + 1`) this is `False` → the
> WebApp identity check passes for any user and the **allow-list + password** are
> the gate. In every other combination it is `True` → only `OWNER_ID` passes the
> WebApp identity check.

**Two-level access control (the 3.7.5 model):**
1. **Identity** — `initData` must be a validly signed Telegram WebApp payload
   (freshness within `INIT_DATA_MAX_AGE_SECONDS`).
2. **Allow-list** — the Telegram `user.id` must be in the owner's allow-list
   (or be the owner). Knowing the password is **not** sufficient if the account
   is not authorized.
3. **Grant** — the user must have a valid per-user grant from the shared
   password (7-day grants; 10-level lockout, 1 min → 7 days, 5 failures/level).

**Password bootstrap (once, by the owner):** after enabling the profile, the
owner opens the Mini App and the *set-password* form appears (min 8 chars,
confirm match). The password is stored argon2id-hashed in the DB; **it is never
written to `.env` and is not an env var**. Then the owner authorizes each trusted
user (by Telegram id) in the "Доступ" tab; each enters the password once.

## Queue / delivery

| Variable | Default | Release value | Purpose |
|---|---|---|---|
| `QUEUE_MAX_PARALLEL` | `2` | unchanged | Concurrent send workers. |
| `QUEUE_MAX_ATTEMPTS` | `3` | unchanged | Max delivery attempts before a task is failed. |
| `QUEUE_BASE_BACKOFF` | `120.0` | unchanged | Base backoff (seconds) between retries. |
| `QUEUE_LEASE_SECONDS` | `600.0` | unchanged | How long a task is held (leased) by a worker. |
| `QUEUE_POLL_INTERVAL` | `3.0` | unchanged | Worker poll interval (seconds). |

## Notifications

| Variable | Default | Release value | Purpose |
|---|---|---|---|
| `NOTIFY_ENABLED` | `1` | unchanged | Send the owner a periodic summary. `0`/`false`/`no` disables. |
| `NOTIFY_INTERVAL` | `900.0` | unchanged | Summary interval (seconds). |

## Runtime / paths

| Variable | Default | Release value | Purpose |
|---|---|---|---|
| `MYMP4_DATA_DIR` | `<repo>/data` | unchanged | Where `data.db`, `session.session`, `frames/`, `media-cache/`, and the backup safety snapshots live. **Do not point it at a shared/mutable location.** |
| `PORT` | `8080` | unchanged | FastAPI bind port (bound to `127.0.0.1`; reached via Tailscale Funnel → Cloudflare Worker). |

## What must **not** change

- `.env` contents (tokens, `API_HASH`, MTProxy secret) — never logged, copied, or
  committed. The only `.env` edit this release makes is the two `AUTH_*` lines
  (Phase B).
- `data/session.session` (the authorized Telegram session) — never deleted/moved.
- `data/data.db` — the v9 migration is additive and auto-run; never hand-rewritten.
- The **allow-list lives in the DB** — back it up with the DB (the WAL-aware
  backup includes `allowed_users`). Never treat it as a secret; it is data.
- Telethon version — stays **1.45.0** (pinned in `requirements.txt`).
- Any other service on the host (`mybot`, RailwayWizzard/Postgres, Samba, Uptime
  Kuma, Tailscale, `cloudflared.service`, Flowseal `tg-ws-proxy`).

## Minimal `.env` delta (activation)

Only **two lines** (everything else unchanged):

```
AUTH_REQUIRED=1
AUTH_MULTI_USER=1
```

**FFmpeg** is **not** a `.env` value. It is a host prerequisite for the *full*
feature (video frame thumbnails). GMKtec K12 currently has none — the app runs
and the Mini App shows a warning; `sudo apt-get install -y ffmpeg` enables
thumbnails (see `DEPLOYMENT-3.7.5.md` Stage 2).
