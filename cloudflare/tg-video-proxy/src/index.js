const HOP = ["connection","keep-alive","proxy-authenticate","proxy-authorization","te","trailer","transfer-encoding","upgrade"];

// 3.16.4: the origin (Tailscale Funnel over a flaky 2.4 GHz uplink) can
// BLACK-HOLE connections: TCP accepts, no bytes ever arrive. Without a
// timeout the Worker hung until the platform killed it and the Mini App
// showed an eternal spinner. An honest 504 after UPSTREAM_TIMEOUT_MS is
// strictly better — Telegram's WebView retries and the owner sees an error
// instead of a freeze.
const UPSTREAM_TIMEOUT_MS = 25000;
// Tests can shorten it via env.UPSTREAM_TIMEOUT_MS (ms).
function upstreamTimeoutMs(env) {
  const v = Number(env && env.UPSTREAM_TIMEOUT_MS);
  return Number.isFinite(v) && v > 0 ? v : UPSTREAM_TIMEOUT_MS;
}

function scrub(headers, drop) {
  const out = new Headers();
  for (const [name, value] of headers) {
    if (!drop.includes(name.toLowerCase())) out.append(name, value);
  }
  return out;
}

export default {
  async fetch(request, env) {
    const base = new URL(env.TARGET);
    const url = new URL(request.url);
    url.protocol = base.protocol;
    url.host = base.host;
    const drop = HOP.slice();
    const headers = scrub(request.headers, drop);
    headers.set("host", base.host);
    const method = request.method;
    const body = (method === "GET" || method === "HEAD") ? null : request.body;
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), upstreamTimeoutMs(env));
    let upstream;
    try {
      upstream = await fetch(url.toString(), {
        method, headers, body, redirect: "manual", signal: ctl.signal,
      });
    } catch (e) {
      clearTimeout(timer);
      const timedOut = String((e && e.name) || e) === "AbortError";
      return new Response(
        timedOut
          ? "origin timeout: the Mini App server did not answer in time"
          : "origin unreachable",
        { status: timedOut ? 504 : 502,
          headers: { "content-type": "text/plain; charset=utf-8" } });
    }
    clearTimeout(timer);
    const out = scrub(upstream.headers, drop);
    return new Response(upstream.body, { status: upstream.status, statusText: upstream.statusText, headers: out });
  }
};
