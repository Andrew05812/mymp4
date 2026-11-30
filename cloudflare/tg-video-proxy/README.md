# tg-video-proxy (reference source)

Cloudflare Worker that publishes the tg-video Telegram Mini App at

    https://tg-video-proxy.andrey05812andrey05812.workers.dev/

and forwards every request to the Tailscale Funnel origin
`https://mysw.taildbba3c.ts.net`.

## Why this directory exists

Earlier audits found a mismatch: the Worker answered on the public URL, but
the repository contained no deployable source for it. This directory is the
reference implementation of the *observed* contract. It is not a byte copy of
whatever is stored in the Cloudflare dashboard.

Verified against the live Worker and the live Funnel origin on 2026-11-30
with `./contract-check.sh` (12 checks, all pass):

| Property | Observed behaviour |
|---|---|
| Method, path, query | forwarded unchanged |
| Response body | byte-identical to the origin |
| Status codes | 200, 206, 307, 404, 405 passed through |
| `etag`, `content-length`, `content-type`, `accept-ranges` | passed through |
| `range` requests | 206 + `content-range` preserved |
| `accept-encoding: gzip` | Cloudflare may gzip at the edge; decoded body is identical |
| Upstream `location` | forwarded **verbatim** (still points at the Funnel host) |
| `last-modified`, `server` | not visible to clients |
| Auth model | untouched: the Mini App validates Telegram `initData` itself |

`location` passthrough is intentional parity, not a recommendation. The Mini
App only issues slash-less routes, so browsers never see that redirect; if a
custom domain is added later, rewrite `Location` at the Worker.

## Files

- `src/index.js` - the Worker (ES module, no dependencies, no secrets).
- `src/index.test.mjs` - unit tests with a stubbed `fetch`.
- `wrangler.toml` - deploy config; upstream is the public `TARGET` var.
- `contract-check.sh` - compares the published Worker with the origin.

## Deploy

Requires Cloudflare account access; no credentials live in this repository or
on the GMKtec host, so deployment is an operator step:

    cd cloudflare/tg-video-proxy
    npx wrangler deploy

Keep the existing Worker name and route. Do not delete the dashboard copy until
a deploy from this source has passed `./contract-check.sh` in production.

## Verify

    node --check src/index.js
    node --test src/index.test.mjs
    ./contract-check.sh

All three use public endpoints and send no token or initData.
