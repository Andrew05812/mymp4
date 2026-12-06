# mymp4 3.7.4 — Production Configuration (GMKtec K12)

Complete inventory of every environment variable the app reads, with its default,
whether it is required in production, the value recommended for the **3.7.4 release
profile**, and what it controls. Secrets are **not** reproduced here — only the
variable names. Values live in `data/` / `.env` on the server.

> The **3.7.4 release profile** is `AUTH_REQUIRED=1` + `AUTH_MULTI_USER=1`
> (the owner bootstraps the password once via the Mini App; trusted users enter it;
> per-user access can be revoked). Everything else keeps its current/default value.

## Core (required)

| Variable | Default | Required in prod | Release value | Purpose |
|---|---|---|---|---|
| `BOT_TOKEN` | — (no default) | **Yes** | unchanged | Main bot token. The Mini App's `initData` is signed against it. |
| `BOT_TOKENS_EXTRA` | *(empty)* | No | unchanged | Optional comma-separated **extra** bot tokens (multi-bot). `initData` is validated against any of them. |
| `OWNER_ID` | — (no default) | **Yes** | unchanged | The owner's Telegram `user.id`. Gates `set-password` / `revoke`; when `AUTH_REQUIRED` is off, `enforce_owner` keeps the API owner-only. |
| `TARGET_CHAT` | — (no default) | **Yes** | unchanged | The destination channel/chat for forwarded posts. |
| `API_ID` | `0` (must be >0 for real client) | **Yes** (real transport) | unchanged | Telegram API id (my.telegram.org). Only used by the real client factory. |
| `API_HASH` | — (no default) | **Yes** (real transport) | unchanged | Telegram API hash. Only used by the real client factory. |

## Telegram transport (MTProxy)

| Variable | Default | Required | Release value | Purpose |
|---|---|---|---|---|
| `TG_WS_PROXY_HOST` | `127.0.0.1` | No | unchanged | Flowseal `tg-ws-proxy` MTProto host. |
| `TG_WS_PROXY_PORT` | `1443` | No | unchanged | MTProto port (1..65535). |
| `TG_WS_PROXY_SECRET` | *(empty)* → falls back to the env file | No | unchanged | MTProxy secret (32 hex, optional `dd` prefix). Env var takes precedence. |
| `TG_WS_PROXY_ENV_FILE` | `~/.config/tg-ws-proxy-test/proxy.env` | No | unchanged | File the secret is read from when `TG_WS_PROXY_SECRET` is unset. |
| `MYMP4_TELEGRAM_CLIENT_FACTORY` | *(empty)* → real MTProxy client | No | **leave empty** | **Test-only seam**: `module:attr` that builds a client. Must be **unset in production** so the real MTProxy client is used. |

## Auth (the 3.7.4 release profile)

| Variable | Default | Release value | Purpose |
|---|---|---|---|
| `AUTH_REQUIRED` | `0` | **`1`** | When `1`, the Mini App's password gate is **enforced**: a valid `initData` **and** a non-expired, non-locked per-user access grant are required for every data endpoint. When `0`, access is owner-only (via `enforce_owner`) and there is no password gate. |
| `AUTH_MULTI_USER` | `0` | **`1`** | When `1` (and `AUTH_REQUIRED=1`), **any** Telegram user may *attempt* the WebApp identity; the **password grant** is the real access control (the owner shares the password with trusted users). When `0`, `enforce_owner` stays active (owner-only) even with auth on. |
| `INIT_DATA_MAX_AGE_SECONDS` | `3600` | unchanged | Maximum age of a Telegram `initData` before it is rejected (freshness window). |

> **`ENFORCE_OWNER` is derived, not set:** `ENFORCE_OWNER = (not AUTH_MULTI_USER) or
> (not AUTH_REQUIRED)`. In the release profile (`1 + 1`) this is `False` → the WebApp
> identity check passes for any user and the **password** is the gate. In every other
> combination it is `True` → only `OWNER_ID` passes the WebApp identity check.

**Password bootstrap (once, by the owner):** after enabling the profile, the owner
opens the Mini App and sets the password. This calls `POST /api/auth/set-password`,
gated by the owner's identity (works even while locked out). The password is stored
argon2id-hashed in the DB (`access` / `auth.password_hash`); **it is never written to
`.env` and is not an env var**. 7-day grants; 10-level lockout (1 min → 7 days).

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
| `MYMP4_DATA_DIR` | `<repo>/data` | unchanged | Where `data.db`, `session.session`, `frames/`, backups' safety snapshots live. **Do not point it at a shared/mutable location.** |
| `PORT` | `8080` | unchanged | FastAPI bind port (bound to `127.0.0.1`; reached via Tailscale Funnel → Cloudflare Worker). |

## What must **not** change

- `.env` contents (tokens, `API_HASH`, MTProxy secret) — never logged, copied, or
  committed.
- `data/session.session` (the authorized Telegram session) — never deleted/moved.
- `data/data.db` — the migration is additive and auto-run; never hand-rewritten.
- Telethon version — stays **1.45.0** (pinned in `requirements.txt`).
- Any other service on the host (`mybot`, RailwayWizzard/Postgres, Samba, Uptime Kuma,
  Tailscale, `cloudflared.service`, Flowseal `tg-ws-proxy`).

## Minimal 3.7.4 `.env` delta (activation)

Only **two lines** are added to enable the release profile (everything else is
unchanged). See `DEPLOYMENT-3.7.4.md` Stage 6 for the exact, verified procedure:

```
AUTH_REQUIRED=1
AUTH_MULTI_USER=1
```
