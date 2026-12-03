"""Prove where the QA browser is physically running.

Launches Chromium (headed by default), opens the QA page and prints a JSON
record with the machine identity: hostname, OS, Python PID, browser
executable path, plus a screenshot. Use it to verify that QA runs on the
developer machine instead of the production server.

    python tests/e2e/probe_env.py [--base http://127.0.0.1:8091] [--out DIR]
                                  [--headed/--headless]
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from playwright.sync_api import sync_playwright


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--base", default=os.environ.get("QA_BASE", "http://127.0.0.1:8091"))
    ap.add_argument("--out", default=str(Path(__file__).resolve().parents[2] / "qa-artifacts" / "probe"))
    ap.add_argument("--headless", action="store_true",
                    help="run headless (default is headed/visible)")
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as pw:
        exec_path = pw.chromium.executable_path
        br = pw.chromium.launch(headless=args.headless)
        try:
            page = br.new_page(viewport={"width": 1280, "height": 800})
            page.goto(args.base + "/qa", wait_until="domcontentloaded")
            page.wait_for_timeout(2000)
            shot = out / "probe.png"
            page.screenshot(path=str(shot))
            record = {
                "hostname": platform.node(),
                "os": platform.platform(),
                "python_pid": os.getpid(),
                "chromium_executable": exec_path,
                "chromium_version": br.version,
                "base": args.base,
                "title": page.title(),
                "screenshot": str(shot),
            }
        finally:
            br.close()

    text = json.dumps(record, indent=2, ensure_ascii=False)
    print(text)
    (out / "probe.json").write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
