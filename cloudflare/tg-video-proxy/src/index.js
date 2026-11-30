const HOP = ["connection","keep-alive","proxy-authenticate","proxy-authorization","te","trailer","transfer-encoding","upgrade"];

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
    const upstream = await fetch(url.toString(), { method, headers, body, redirect: "manual" });
    const out = scrub(upstream.headers, drop);
    return new Response(upstream.body, { status: upstream.status, statusText: upstream.statusText, headers: out });
  }
};
