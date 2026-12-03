#!/usr/bin/env python3
"""Local QA control for the tg-video Mini App (native, no production involved).

All state is local to the machine: the fixture app runs on 127.0.0.1, the
throwaway SQLite lives under .qa-runtime/, browser artifacts under
docs/qa/<iter>/. The production server is never touched by this tool.

Usage:
    python scripts/qa.py up|down|status|reset
    python scripts/qa.py test            # unit/API pytest suite
    python scripts/qa.py e2e             # C1-C6 + user session + edge
    python scripts/qa.py visual          # visual matrix + UX checks
    python scripts/qa.py report          # summarize docs/qa/<iter> results

Options:
    --port PORT     fixture port (default 8091)
    --iter ITER     QA iteration label for artifacts (default 3.5.3)
    --headless      run browser sessions headless (default is headed)
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / ".qa-runtime"
WORK = RUNTIME / "work"
PIDFILE = RUNTIME / "fixture.pid"
LOG = RUNTIME / "fixture.log"


def is_windows() -> bool:
    return os.name == "nt"


def venv_python() -> Path:
    """Python interpreter of the QA venv, creating it when missing."""
    rel = "Scripts/python.exe" if is_windows() else "bin/python"
    venv_py = ROOT / ".venv" / rel
    if venv_py.exists():
        return venv_py
    base = Path(sys.executable).resolve()
    print(f"[qa] venv missing - creating at {ROOT / '.venv'} with {base}")
    subprocess.run([str(base), "-m", "venv", str(ROOT / ".venv")], check=True)
    subprocess.run([str(venv_py), "-m", "pip", "install", "-q", "--upgrade", "pip"],
                   check=True)
    subprocess.run([str(venv_py), "-m", "pip", "install", "-q",
                    "-r", "requirements-dev.txt", "playwright"],
                   cwd=ROOT, check=True)
    ensure_chromium(venv_py)
    return venv_py


def chromium_present(py: Path) -> bool:
    del py  # kept for a stable signature
    base = Path.home() / (".local/share/ms-playwright" if sys.platform.startswith("linux")
                          else ("AppData/Local/ms-playwright" if sys.platform.startswith("win")
                                else "Library/Caches/ms-playwright"))
    return any(base.glob("chromium-*")) if base.exists() else False


def ensure_chromium(py: Path) -> None:
    if chromium_present(py):
        return
    print("[qa] installing Chromium via Playwright ...")
    subprocess.run([str(py), "-m", "playwright", "install", "chromium"], check=True)


def base_url(port: int) -> str:
    return f"http://127.0.0.1:{port}"


def health(port: int) -> dict | None:
    try:
        with urllib.request.urlopen(base_url(port) + "/healthz", timeout=2) as r:
            return json.loads(r.read().decode())
    except Exception:
        return None


def port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def fixture_pid() -> int | None:
    if not PIDFILE.exists():
        return None
    try:
        pid = int(PIDFILE.read_text().strip())
    except ValueError:
        return None
    if is_windows():
        r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"],
                           capture_output=True, text=True)
        return pid if str(pid) in r.stdout else None
    try:
        os.kill(pid, 0)
        return pid
    except OSError:
        return None


def cmd_up(args) -> int:
    py = venv_python()
    ensure_chromium(py)
    pid = fixture_pid()
    if pid and health(args.port):
        print(f"[qa] fixture already running (pid {pid}) at {base_url(args.port)}")
        return 0
    if port_open(args.port):
        print(f"[qa] port {args.port} is busy and no fixture pid found - "
              f"fix manually, refusing to start")
        return 1
    RUNTIME.mkdir(exist_ok=True)
    if WORK.exists():
        shutil.rmtree(WORK, ignore_errors=True)
    # Kept open for the child process lifetime on purpose.
    out = open(LOG, "a", encoding="utf-8")  # noqa: SIM115
    proc = subprocess.Popen(
        [str(py), "tests/e2e/fixture_app.py",
         "--port", str(args.port), "--workdir", str(WORK)],
        cwd=ROOT, stdout=out, stderr=subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    PIDFILE.write_text(str(proc.pid), encoding="utf-8")
    for _ in range(30):
        if health(args.port):
            print(f"[qa] fixture ready at {base_url(args.port)} (pid {proc.pid}), "
                  f"workdir {WORK}")
            return 0
        if proc.poll() is not None:
            print(f"[qa] fixture exited early, log: {LOG}")
            return 1
        time.sleep(1)
    print(f"[qa] fixture did not become healthy in 30s, log: {LOG}")
    return 1


def cmd_down(args) -> int:
    pid = fixture_pid()
    if not pid:
        print("[qa] fixture is not running")
        return 0
    if is_windows():
        subprocess.run(["taskkill", "/F", "/PID", str(pid)],
                       capture_output=True)
    else:
        os.kill(pid, 15)
    for _ in range(15):
        if not port_open(args.port):
            PIDFILE.unlink(missing_ok=True)
            print(f"[qa] fixture stopped (pid {pid})")
            return 0
        time.sleep(0.5)
    print(f"[qa] port {args.port} still open after stop - check manually")
    return 1


def cmd_status(args) -> int:
    pid = fixture_pid()
    h = health(args.port)
    print(json.dumps({
        "fixture_pid": pid,
        "port": args.port,
        "health": h,
        "workdir": str(WORK),
        "artifacts": str(ROOT / "docs" / "qa" / args.iter),
    }, indent=2))
    return 0 if (pid and h) else 1


def cmd_reset(args) -> int:
    rc = cmd_down(args)
    if rc:
        return rc
    if WORK.exists():
        shutil.rmtree(WORK, ignore_errors=True)
    print("[qa] workdir wiped")
    return cmd_up(args)


def run_scripts(args, specs: list[tuple[str, list[str], dict]]) -> int:
    base = base_url(args.port)
    if not health(args.port):
        print("[qa] fixture not healthy - run 'qa up' first")
        return 1
    out_dir = ROOT / "docs" / "qa" / args.iter
    out_dir.mkdir(parents=True, exist_ok=True)
    failed = 0
    for name, argv, env in specs:
        print(f"[qa] === {name} ===", flush=True)
        e = dict(os.environ)
        e.update({"QA_BASE": base, "QA_APP_URL": base, **env})
        rc = subprocess.run([str(venv_python()), "tests/e2e/" + argv[0], *argv[1:]],
                            cwd=ROOT, env=e).returncode
        if rc:
            failed += 1
            print(f"[qa] {name} FAILED (exit {rc})")
        else:
            print(f"[qa] {name} ok")
    return 1 if failed else 0


def cmd_test(args) -> int:
    py = venv_python()
    print("[qa] running unit/API pytest suite ...")
    return subprocess.run([str(py), "-m", "pytest", "tests", "-q"], cwd=ROOT).returncode


def cmd_e2e(args) -> int:
    out = ROOT / "docs" / "qa" / args.iter
    return run_scripts(args, [
        ("c1c2", ["c1c2_session.py"], {"QA_OUT": str(out / "c1c2")}),
        ("c3c4", ["c3c4_session.py"], {"QA_OUT": str(out / "c3c4")}),
        ("user-session", ["user_session.py"], {"QA_OUT": str(out / "session-user")}),
        ("edge", ["edge_session.py"], {"QA_OUT": str(out / "session-edge")}),
    ])


def cmd_visual(args) -> int:
    out = ROOT / "docs" / "qa" / args.iter
    return run_scripts(args, [
        ("visual-matrix", ["visual_qa.py", "--out", str(out / "visual")], {}),
        ("ux", ["ux_qa.py", "--out", str(out / "ux")], {}),
    ])


def cmd_report(args) -> int:
    out = ROOT / "docs" / "qa" / args.iter
    if not out.exists():
        print(f"[qa] no artifacts at {out}")
        return 1
    rows = []
    for path in sorted(out.rglob("*.json")):
        if path.name in ("session.json", "report.json", "ux-report.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception as exc:
                rows.append((str(path.relative_to(out)), f"unreadable: {exc}"))
                continue
            rel = str(path.relative_to(out))
            if "results" in data:
                res = data["results"]
                ok = sum(1 for r in res if isinstance(r, dict) and r.get("ok"))
                rows.append((rel, f"steps {ok}/{len(res)}"))
            elif "c1" in data:
                rows.append((rel, f"C1 {data['c1']['ok']}/{data['c1']['total']}"
                                  f"  C2 {data['c2']['ok']}/{data['c2']['total']}"))
            elif "total" in data:
                rows.append((rel, f"{data.get('ok', '?')}/{data['total']}"))
            elif "checks" in data:
                rows.append((rel, f"checks {data['checks']} failed {data['failed']}"))
            else:
                rows.append((rel, "no counters"))
    for rel, summary in rows:
        print(f"  {rel:32s} {summary}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["up", "down", "status", "reset",
                                        "test", "e2e", "visual", "report"])
    ap.add_argument("--port", type=int, default=8091)
    ap.add_argument("--iter", default="3.5.3", dest="iter")
    ap.add_argument("--headless", action="store_true")
    args = ap.parse_args()
    return {"up": cmd_up, "down": cmd_down, "status": cmd_status,
            "reset": cmd_reset, "test": cmd_test, "e2e": cmd_e2e,
            "visual": cmd_visual, "report": cmd_report}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
