#!/bin/sh
# Visible-browser QA container.
#   QA_VNC_PASS  - password for the noVNC session (required)
#   QA_APP_URL   - URL the browser opens at start
set -e
: "${QA_VNC_PASS:?QA_VNC_PASS must be set}"
: "${QA_APP_URL:=http://127.0.0.1:8092/qa}"

Xvfb :99 -screen 0 1280x844x24 &
sleep 1
fluxbox >/dev/null 2>&1 &

x11vnc -display :99 -passwd "$QA_VNC_PASS" -forever -shared -quiet &
websockify --web /usr/share/novnc 6080 127.0.0.1:5900 >/dev/null 2>&1 &

if [ "${QA_AUTO_OPEN:-1}" = "1" ]; then
  # Keep a visible Chromium open for interactive observation.
  python3 - <<'PY' &
import os
from playwright.sync_api import sync_playwright
with sync_playwright() as pw:
    br = pw.chromium.launch(headless=False, args=["--no-sandbox", "--start-maximized"])
    ctx = br.new_context(viewport={"width": 1280, "height": 800})
    pg = ctx.new_page()
    pg.goto(os.environ.get("QA_APP_URL", "http://127.0.0.1:8092/qa"))
    pg.wait_for_timeout(2500)
    br.close()
PY
fi
echo "noVNC: http://0.0.0.0:6080/vnc.html  (password auth)"
exec tail -f /dev/null
