import { test, afterEach } from "node:test";
import assert from "node:assert/strict";
import worker from "./index.js";

const ENV = { TARGET: "https://video.example.ts.net" };
const realFetch = globalThis.fetch;
afterEach(() => { globalThis.fetch = realFetch; });

function stub(handler) {
  globalThis.fetch = async (url, init) => {
    const seen = { url: String(url), init: init || {} };
    return handler(seen);
  };
}

test("keeps path, query and method", async () => {
  let seen;
  stub((s) => { seen = s; return new Response("ok", { status: 200 }); });
  const res = await worker.fetch(new Request("https://proxy.example/?a=1&b=2", { method: "GET" }), ENV);
  assert.equal(res.status, 200);
  assert.equal(seen.url, "https://video.example.ts.net/?a=1&b=2");
  assert.equal(seen.init.method, "GET");
  assert.equal(seen.init.headers.get("host"), "video.example.ts.net");
});

test("strips hop-by-hop headers in both directions", async () => {
  let seen;
  stub((s) => { seen = s; return new Response("x", { headers: { "keep-alive": "timeout=5", etag: "abc" } }); });
  const res = await worker.fetch(new Request("https://proxy.example/healthz", {
    headers: { connection: "keep-alive", "x-test": "1" },
  }), ENV);
  assert.equal(seen.init.headers.get("connection"), null);
  assert.equal(seen.init.headers.get("x-test"), "1");
  assert.equal(res.headers.get("keep-alive"), null);
  assert.equal(res.headers.get("etag"), "abc");
});

test("passes status and messages through", async () => {
  stub(() => new Response(JSON.stringify({ detail: "not found" }), {
    status: 404, headers: { "content-type": "application/json" },
  }));
  const res = await worker.fetch(new Request("https://proxy.example/nope"), ENV);
  assert.equal(res.status, 404);
  assert.match(await res.text(), /not found/);
});

test("does not follow upstream redirects", async () => {
  let seen;
  stub((s) => { seen = s; return new Response(null, {
    status: 307, headers: { location: "https://video.example.ts.net/healthz" },
  }); });
  const res = await worker.fetch(new Request("https://proxy.example/healthz/"), ENV);
  assert.equal(seen.init.redirect, "manual");
  assert.equal(res.status, 307);
  assert.equal(res.headers.get("location"), "https://video.example.ts.net/healthz");
});

test("forwards request body for writes", async () => {
  let seen;
  stub((s) => { seen = s; return new Response("ok", { status: 201 }); });
  const req = new Request("https://proxy.example/api/x", { method: "POST", body: "{}" });
  await worker.fetch(req, ENV);
  assert.ok(seen.init.body);
});

test("requires TARGET", async () => {
  await assert.rejects(() => worker.fetch(new Request("https://evt"), {}));
});

test("returns an honest 504 when the origin black-holes the request", async () => {
  globalThis.fetch = (_url, init) =>
    new Promise((_resolve, reject) => {
      const sig = init && init.signal;
      if (sig) {
        sig.addEventListener("abort", () => {
          const e = new Error("aborted");
          e.name = "AbortError";
          reject(e);
        });
      }
    });
  const res = await worker.fetch(
    new Request("https://proxy.example/healthz"),
    { ...ENV, UPSTREAM_TIMEOUT_MS: "50" });
  assert.equal(res.status, 504);
  assert.match(await res.text(), /origin timeout/);
});

test("returns 502 when the origin refuses the connection", async () => {
  globalThis.fetch = async () => { throw new TypeError("fetch failed"); };
  const res = await worker.fetch(
    new Request("https://proxy.example/healthz"), ENV);
  assert.equal(res.status, 502);
});
