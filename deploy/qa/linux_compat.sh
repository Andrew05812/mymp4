#!/usr/bin/env bash
# mymp4 — Linux/Ubuntu-Server-24.04 compatibility check (run INSIDE the container).
#
# Proves the production environment path, not just `python -m compileall`:
#   * Python + deps install cleanly on Ubuntu 24.04 (Telethon pinned to 1.45.0,
#     the production version);
#   * FFmpeg/ffprobe are present (required for the random-frame feature);
#   * the REAL Telethon 1.45.0 client constructs and the API surface the app
#     relies on actually exists in that exact version;
#   * the real `app.py` entrypoint starts, migrates the DB, serves /healthz,
#     shuts down GRACEFULLY on SIGTERM, and restarts on the same (migrated) DB;
#   * real FFmpeg frame generation works end-to-end.
#
# Exit code 0 = every check passed.
set -u
cd /app

PASS=0; FAIL=0
ok()   { echo "  PASS  $1"; PASS=$((PASS+1)); }
bad()  { echo "  FAIL  $1"; FAIL=$((FAIL+1)); }
# curl is not in the ubuntu:24.04 base image; use Python's stdlib for health.
health() {
  $PY -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=2)" >/dev/null 2>&1
}

echo "== [1/6] System packages =="
export DEBIAN_FRONTEND=noninteractive
if command -v python3 >/dev/null 2>&1 && command -v ffmpeg >/dev/null 2>&1 && command -v ffprobe >/dev/null 2>&1; then
  ok "python3/ffmpeg/ffprobe already present (prebuilt base)"
else
  apt-get update -qq >/dev/null 2>&1
  apt-get install -y -qq python3 python3-venv ffmpeg >/dev/null 2>&1
  command -v python3 >/dev/null 2>&1 && ok "python3 installed ($(python3 --version 2>&1))" || bad "python3 missing"
  command -v ffmpeg  >/dev/null 2>&1 && ok "ffmpeg installed ($(ffmpeg -version 2>&1 | head -1))" || bad "ffmpeg missing"
  command -v ffprobe >/dev/null 2>&1 && ok "ffprobe installed" || bad "ffprobe missing"
fi
PY=/opt/venv/bin/python
command -v "$PY" >/dev/null 2>&1 || python3 -m venv /opt/venv >/dev/null 2>&1

echo "== [2/6] Python env + dependencies (requirements.txt) =="
if "$PY" -c "import telethon, fastapi, uvicorn" >/dev/null 2>&1; then
  ok "python deps already present (prebuilt base)"
else
  "$PY" -m pip install -q --upgrade pip >/dev/null 2>&1
  "$PY" -m pip install -q -r /app/requirements.txt >/dev/null 2>&1 \
    && ok "requirements.txt installed" || bad "pip install failed"
fi
"$PY" -c "import telethon; print('  telethon', telethon.__version__)" 2>&1
"$PY" -c "import fastapi, uvicorn; print('  fastapi+uvicorn OK')" 2>&1 && ok "fastapi+uvicorn import" || bad "fastapi import"

echo "== [3/6] REAL Telethon version + API surface =="
API_REPORT=$($PY - <<'PYEOF' 2>&1
import telethon
from telethon import TelegramClient, events
from telethon import connection as _c
missing = []
# The exact attributes/methods the app calls. All must exist in THIS version.
need = {
  "TelegramClient.qr_login":            getattr(TelegramClient, "qr_login", None),
  "TelegramClient.iter_dialogs":        getattr(TelegramClient, "iter_dialogs", None),
  "TelegramClient.download_media":      getattr(TelegramClient, "download_media", None),
  "TelegramClient.forward_messages":    getattr(TelegramClient, "forward_messages", None),
  "TelegramClient.get_entity":          getattr(TelegramClient, "get_entity", None),
  "TelegramClient.get_me":              getattr(TelegramClient, "get_me", None),
  "TelegramClient.is_user_authorized":  getattr(TelegramClient, "is_user_authorized", None),
  "TelegramClient.is_connected":        getattr(TelegramClient, "is_connected", None),
  "TelegramClient.send_file":           getattr(TelegramClient, "send_file", None),
  "TelegramClient.run_until_disconnected": getattr(TelegramClient, "run_until_disconnected", None),
  "events.NewMessage":                  getattr(events, "NewMessage", None),
  "ConnectionTcpMTProxyRandomizedIntermediate":
      getattr(_c, "ConnectionTcpMTProxyRandomizedIntermediate", None),
}
for k, v in need.items():
    if v is None:
        missing.append(k)
# construct a REAL client (no connection) to prove the 1.45.0 constructor path
import tempfile
try:
    c = TelegramClient(tempfile.mktemp(suffix=".session"), 123, "0"*32,
                       connection=_c.ConnectionTcpMTProxyRandomizedIntermediate,
                       proxy=("127.0.0.1", 1443, "0"*32))
    constructed = True
except Exception as e:
    constructed = False
    missing.append(f"constructor: {e}")
print("TELETHON", telethon.__version__)
print("MISSING", ",".join(missing) if missing else "none")
print("CONSTRUCTED", constructed)
PYEOF
)
echo "$API_REPORT"
echo "$API_REPORT" | grep -q "MISSING none" && ok "Telethon API surface complete" || bad "Telethon API surface incomplete"
echo "$API_REPORT" | grep -q "CONSTRUCTED True" && ok "real TelegramClient constructs" || bad "TelegramClient construction failed"
echo "$API_REPORT" | grep -q "TELETHON 1.45.0" && ok "Telethon pinned to 1.45.0 (production)" || bad "unexpected Telethon version"

echo "== [4/6] Real app.py entrypoint: start / migrate / health / SIGTERM / restart =="
DATADIR=$(mktemp -d)
export MYMP4_DATA_DIR="$DATADIR"
export BOT_TOKEN="fake:token" OWNER_ID="12345" TARGET_CHAT="1001" PORT="8080" AUTH_REQUIRED="1"
export MYMP4_TELEGRAM_CLIENT_FACTORY="qa_fake_client:make_fake_client"
export QA_FAKE_TELEGRAM_DISCONNECT_AFTER="600"   # stay up; we send SIGTERM ourselves

$PY app.py > "$DATADIR/run1.log" 2>&1 &
APP=$!
HEALTHY=0
for i in $(seq 1 40); do
  if health; then HEALTHY=1; break; fi
  sleep 0.5
done
[ "$HEALTHY" = "1" ] && ok "app healthy on Ubuntu" || { bad "app not healthy"; tail -20 "$DATADIR/run1.log"; }
SCHEMA=$($PY -c "import sqlite3;c=sqlite3.connect('$DATADIR/data.db');print(c.execute(\"select value from meta where key='schema_version'\").fetchone()[0])" 2>&1)
[ "$SCHEMA" = "9" ] && ok "DB migrated to schema v9 on Linux" || bad "schema=$SCHEMA (expected 9)"
# graceful shutdown on SIGTERM
kill -TERM $APP 2>/dev/null
for i in $(seq 1 30); do kill -0 $APP 2>/dev/null || break; sleep 0.5; done
if grep -q "graceful shutdown complete" "$DATADIR/run1.log"; then
  ok "SIGTERM -> graceful shutdown (flush + stop clients + SVC_STOP)"
else
  bad "no graceful-shutdown log line"; tail -15 "$DATADIR/run1.log"
fi
# restart on the SAME migrated DB -> recovers
$PY app.py > "$DATADIR/run2.log" 2>&1 &
APP2=$!
HEALTHY2=0
for i in $(seq 1 40); do
  if health; then HEALTHY2=1; break; fi
  sleep 0.5
done
[ "$HEALTHY2" = "1" ] && ok "restart on migrated DB recovers" || bad "restart failed; $(tail -5 "$DATADIR/run2.log")"
kill -TERM $APP2 2>/dev/null; wait $APP2 2>/dev/null

echo "== [5/6] Real FFmpeg frame generation =="
FF_OK=$($PY - <<'PYEOF' 2>&1
import subprocess, tempfile, os
from app.core import frames
tmp = tempfile.mkdtemp()
vid = os.path.join(tmp, "v.mp4")
subprocess.run([frames.find_ffmpeg(), "-y", "-f", "lavfi", "-i",
                "testsrc=duration=8:size=320x240:rate=25", "-pix_fmt", "yuv420p", vid],
               capture_output=True, timeout=60, check=True)
dur = frames.probe_duration(vid)
res = frames.regenerate_frame(vid, out_dir=tmp, post_id=1, duration=dur)
good = (dur > 0 and os.path.exists(res.path) and os.path.getsize(res.path) > 0
        and res.width > 0 and frames.SAMPLE_LO*dur - 0.05 <= res.at_seconds <= frames.SAMPLE_HI*dur + 0.05)
print("DUR", round(dur,2), "AT", res.at_seconds, "WH", res.width, "x", res.height, "GOOD", good)
PYEOF
)
echo "$FF_OK"
echo "$FF_OK" | grep -q "GOOD True" && ok "FFmpeg frame generation works on Linux" || bad "frame generation failed"

echo "== [6/6] Unicode + paths sanity =="
$PY -c "
import pathlib
p = pathlib.Path('$DATADIR/юникод-тест.db')
p.write_text('ок')
assert p.read_text() == 'ок'
print('unicode path OK')
" 2>&1 && ok "Unicode path handling" || bad "Unicode path handling"

echo ""
echo "================================================"
echo "LINUX COMPAT: $PASS passed, $FAIL failed"
echo "================================================"
[ "$FAIL" = "0" ]
