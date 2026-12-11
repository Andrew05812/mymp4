# Real-Telegram Acceptance — 3.10.0 (honest)

> **SUPERSEDED by 3.10.1 (2026-12-11):** the "BLOCKED" items below were
> **unblocked** — three dedicated test resources (`@mymp4grouptest` forum,
> `@mymp4grouptest2` group, `@mymp4channeltest` channel) now exist, and real-TG
> delivery to a **forum topic** (reply_to), a **group** and a **channel** was
> executed on production in safe mode (no `routing_mode` switch). See
> [`../3.10.1/real-telegram-acceptance.md`](../3.10.1/real-telegram-acceptance.md)
> and [`../3.10.1/topics-production-acceptance.md`](../3.10.1/topics-production-acceptance.md).

Principle: local `FakeClient` / in-process E2E is **not** real-Telegram
acceptance. Only behaviour actually observed against a live Telegram surface is
`PASS (real-TG)`. We never fake a PASS.

## PASS (real-TG) — observed against live Telegram

| Item | Evidence |
|---|---|
| App boots & connects through Flowseal `127.0.0.1:1443` | `healthz` `telegram_connected:true` (production + fixture profile) |
| Catalog/post **reading** from real channels | the 3.9.0 capability (unchanged in 3.10.0) — 31 real albums across 6 sources on prod |

These confirm the app is healthy and the Telegram link works; they are **not**
claims about Topics delivery.

## BLOCKED (needs a real-TG surface not safely available)

| Item | Why BLOCKED | What IS verified instead |
|---|---|---|
| **Topics forum delivery** (`send_file(..., reply_to=topic_id)` to a real forum channel) | No safe test channel; won't post to production working channels | Routing decision, dedup, album-as-unit, per-dest dedup — all unit + E2E (`test_topics`, `e2e_393`); the `reply_to` send is the same code 3.9.0 uses for category topics |
| Multi-Topic delivery to several real destinations at once | No multi-destination test channel | `allowed_destinations` dedup + `delivered_dests` retry logic (unit/E2E) |
| Real retry-after-failure across real destinations | Can't induce a safe real failure mid-delivery | `delivered_dests` skip-already-sent logic (code + unit) |

## Not applicable

- No new Telegram **authentication** surface (same initData/session as 3.9.0).
- No change to the Flowseal/MTProxy/Worker A shared infra (out of scope, untouched).

## What would UNBLOCK real-TG Topics acceptance

Any one of:
1. A **dedicated test channel** with forum topics that we own and are allowed to
   post to (a `TARGET` for Topics), **or**
2. A **second reading account** + a safe destination to observe delivery.

Once such a destination exists, the acceptance is: create a Topic pointing at it,
switch `routing_mode=topics`, feed a matching post, and confirm (a) it lands in
the right forum topic, (b) albums arrive intact, (c) a matching multi-Topic post
lands in each destination once.

**Bottom line:** FR-08 is **VERIFIED-LOCAL** (decision + plumbing) and
**BLOCKED** for the real-TG forum send. This is the same honest boundary applied
to FR-03/04/10/11 in 3.9.0. We will not report a real-TG PASS that did not
happen.
