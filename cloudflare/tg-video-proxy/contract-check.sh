#!/usr/bin/env bash
# Compare the published tg-video-proxy Worker with the Tailscale Funnel origin.
# Both URLs are public. No token, initData or secret is sent.
#
#   ./contract-check.sh [worker_url] [funnel_url]
#
# Exit 0 = the proxy is transparent for every case below.
set -u

W="${1:-https://tg-video-proxy.andrey05812andrey05812.workers.dev}"
F="${2:-https://mysw.taildbba3c.ts.net}"
T="$(mktemp -d)"
trap 'rm -rf "$T"' EXIT
fail=0

same() {
  local name="$1" a="$2" b="$3"
  if [ "$a" = "$b" ]; then
    printf 'ok   %-24s %s\n' "$name" "$a"
  else
    printf 'FAIL %-24s\n  worker: %s\n  funnel: %s\n' "$name" "$a" "$b"
    fail=$((fail + 1))
  fi
}

meta() { # meta URL -> status content-type size
  curl -sS -m 20 -o "$2" -w '%{http_code} %{content_type} %{size_download}' "$1"
}

mw=$(meta "$W/healthz" "$T/bw")
mf=$(meta "$F/healthz" "$T/bf")
same "healthz meta" "$mw" "$mf"
cmp -s "$T/bw" "$T/bf" && same "healthz body" same same || same "healthz body" differs differs

mw=$(meta "$W/" "$T/bw")
mf=$(meta "$F/" "$T/bf")
same "root meta" "$mw" "$mf"
cmp -s "$T/bw" "$T/bf" && same "root body" same same || same "root body" differs differs

mw=$(meta "$W/nope" "$T/bw")
mf=$(meta "$F/nope" "$T/bf")
same "404 meta" "$mw" "$mf"

rw=$(curl -sS -m 20 -o /dev/null -D- "$W/healthz/" | grep -i '^location:' | tr -d '\r')
rf=$(curl -sS -m 20 -o /dev/null -D- "$F/healthz/" | grep -i '^location:' | tr -d '\r')
same "redirect location" "$rw" "$rf"
sw=$(curl -sS -m 20 -o /dev/null -w '%{http_code}' "$W/healthz/")
sf=$(curl -sS -m 20 -o /dev/null -w '%{http_code}' "$F/healthz/")
same "redirect status" "$sw" "$sf"

hw=$(curl -sS -m 20 -I "$W/static/ui-ui.css" | tr -d '\r' | grep -Ei '^(content-type|content-length|etag|accept-ranges):' | sort)
hf=$(curl -sS -m 20 -I "$F/static/ui-ui.css" | tr -d '\r' | grep -Ei '^(content-type|content-length|etag|accept-ranges):' | sort)
same "HEAD css headers" "$hw" "$hf"

curl -sS -m 20 -H 'Range: bytes=0-99' -D "$T/rh" -o "$T/rb" "$W/static/ui-ui.css"
curl -sS -m 20 -H 'Range: bytes=0-99' -D "$T/fh" -o "$T/fb" "$F/static/ui-ui.css"
same "range status" "$(head -1 "$T/rh" | tr -d '\r' | cut -d' ' -f2)" "$(head -1 "$T/fh" | tr -d '\r' | cut -d' ' -f2)"
same "range content-range" "$(grep -i '^content-range:' "$T/rh" | tr -d '\r')" "$(grep -i '^content-range:' "$T/fh" | tr -d '\r')"
cmp -s "$T/rb" "$T/fb" && same "range body" same same || same "range body" differs differs

cw=$(curl -sS -m 20 --compressed -H 'Accept-Encoding: gzip' -o "$T/cw" -w '%{http_code} %{content_type}' "$W/static/ui-ui.css")
cf=$(curl -sS -m 20 --compressed -H 'Accept-Encoding: gzip' -o "$T/cf" -w '%{http_code} %{content_type}' "$F/static/ui-ui.css")
same "gzip meta (decoded)" "$cw" "$cf"
if cmp -s "$T/cw" "$T/cf"; then
  same "gzip body (decoded)" same same
else
  printf 'FAIL %-24s\\n' "gzip body (decoded)"
  fail=$((fail + 1))
fi

echo "----"
if [ "$fail" -eq 0 ]; then
  echo "PASS: proxy contract matches the funnel origin"
else
  echo "FAIL: $fail mismatch(es)"
fi
exit "$fail"
