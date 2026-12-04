"""P2 3.5.6 — cross-interface bot <-> Mini App source-pause parity.

Runs the REAL Mini App PauseStore (app.core.pause) and the REAL bot upsert SQL
(verbatim from mysw_bot tgv_source_set_paused) against the SAME scratch SQLite
with the REAL production schema. Proves the 7 transitions + audit + lazy expiry,
and that indefinite/expired state is unambiguous to both sides.
"""
import os, sys, time, sqlite3, importlib.util

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, _ROOT)
DB = os.path.join(_ROOT, ".scratch_p2.db")
SCRATCH = 1

# ---- init the scratch DB with the REAL full schema (app.core.db.Database) ----
try:
    os.remove(DB)
except FileNotFoundError:
    pass
from app.core.db import Database as _Database
_raw = sqlite3.connect(DB, timeout=15)
ma_conn = _Database(_raw).conn   # applies all migrations (incl. source_pause, events)

# ---- load the REAL Mini App PauseStore (dep-free module) ----
_spec = importlib.util.spec_from_file_location("real_pause",
        os.path.join(_ROOT, "app", "core", "pause.py"))
pm = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(pm)

ma_conn.row_factory = sqlite3.Row
ma_store = pm.PauseStore(ma_conn)

# ---- the REAL bot SQL (verbatim from tgv_source_set_paused) ----
def bot_set_paused(source_id, paused, until=None):
    """Exact SQL the deployed bot runs (host python on the same DB)."""
    until_lit = "None"
    if paused and until is not None:
        until_lit = "%.6f" % float(until)
    c = sqlite3.connect(DB, timeout=15); c.row_factory = sqlite3.Row
    if paused:
        op = ("INSERT INTO source_pause(source_id,paused_at,resume_at,reason) "
              "VALUES(?,?,?,?) ON CONFLICT(source_id) DO UPDATE SET "
              "resume_at=excluded.resume_at,reason=excluded.reason")
        c.execute(op, (source_id, time.time(), until, "mysw_bot"))
        c.execute("INSERT INTO admin_audit(ts,action,target,user_id,detail) VALUES(?,?,?,?,?)",
                  (time.time(), "source.pause", str(source_id), None, "mysw_bot"))
    else:
        c.execute("DELETE FROM source_pause WHERE source_id=?", (source_id,))
        c.execute("INSERT INTO admin_audit(ts,action,target,user_id,detail) VALUES(?,?,?,?,?)",
                  (time.time(), "source.resume", str(source_id), None, "mysw_bot"))
    c.commit()
    row = c.execute("SELECT source_id FROM source_pause WHERE source_id=?", (source_id,)).fetchone()
    ok = (row is not None) is paused
    c.close()
    return ok

# ---- the REAL bot read (tgv_sources_all paused-computation, verbatim) ----
def bot_read_paused(source_id):
    c = sqlite3.connect(DB, timeout=15); c.row_factory = sqlite3.Row
    now = time.time()
    r = c.execute("SELECT paused_at, resume_at FROM source_pause WHERE source_id=?",
                  (source_id,)).fetchone()
    c.close()
    paused = (r is not None) and (r["resume_at"] is None or r["resume_at"] > now)
    return {"paused": paused, "resume_at": (r["resume_at"] if r else None)}

LOG = []
def step(name, ok, detail=""):
    LOG.append({"step": name, "ok": bool(ok), "detail": str(detail)})
    print(("PASS " if ok else "FAIL ") + name + ((" | " + str(detail)) if detail else ""))

# ---------- 7 cross-interface transitions ----------
print("== T1: bot sets 1h -> Mini App sees it ==")
ok = bot_set_paused(SCRATCH, True, time.time() + 3600)
step("T1 bot 1h -> MA is_paused", ok and ma_store.is_paused(SCRATCH) is True
     and abs((ma_store.resume_at(SCRATCH) or 0) - (time.time() + 3600)) < 5,
     ma_store.resume_at(SCRATCH))

print("== T2: Mini App sets 6h -> bot sees it ==")
ma_store.pause(SCRATCH, until=time.time() + 6 * 3600, reason="miniapp")
step("T2 MA 6h -> bot paused", bot_read_paused(SCRATCH)["paused"] is True,
     bot_read_paused(SCRATCH))

print("== T3: bot changes duration to 12h -> MA sees NEW deadline ==")
bot_set_paused(SCRATCH, True, time.time() + 12 * 3600)
step("T3 bot 12h -> MA new resume_at", abs((ma_store.resume_at(SCRATCH) or 0) - (time.time() + 12 * 3600)) < 5,
     ma_store.resume_at(SCRATCH))

print("== T4: Mini App changes duration to 24h -> bot sees NEW deadline ==")
ma_store.pause(SCRATCH, until=time.time() + 24 * 3600, reason="miniapp")
step("T4 MA 24h -> bot new resume_at", abs((bot_read_paused(SCRATCH)["resume_at"] or 0) - (time.time() + 24 * 3600)) < 5,
     bot_read_paused(SCRATCH))

print("== T5: bot resumes -> MA sees active ==")
bot_set_paused(SCRATCH, False)
step("T5 bot resume -> MA active", ma_store.is_paused(SCRATCH) is False and ma_store.resume_at(SCRATCH) is None)

print("== T6: Mini App pauses(indef) -> bot sees active-pause ∞ ==")
ma_store.pause(SCRATCH, until=None, reason="miniapp")
rb = bot_read_paused(SCRATCH)
step("T6 MA indef -> bot paused ∞ (resume_at NULL)", rb["paused"] is True and rb["resume_at"] is None, rb)

print("== T7: expiry -> both show active (lazy) ==")
ma_store.pause(SCRATCH, until=time.time() - 10, reason="miniapp")  # already past
time.sleep(0.1)
step("T7 expired -> MA active", ma_store.is_paused(SCRATCH) is False)
step("T7 expired -> bot active", bot_read_paused(SCRATCH)["paused"] is False)

print("== audit: both ops recorded ==")
c = sqlite3.connect(DB, timeout=15); c.row_factory = sqlite3.Row
acts = [r["action"] for r in c.execute("SELECT action FROM admin_audit ORDER BY id DESC LIMIT 5")]
c.close()
step("audit has source.pause + source.resume", "source.pause" in acts and "source.resume" in acts, acts)

print("== re-pause updates resume_at, keeps paused_at (business rule) ==")
bot_set_paused(SCRATCH, True, time.time() + 3600)
c = sqlite3.connect(DB, timeout=15); c.row_factory = sqlite3.Row
first_paused_at = c.execute("SELECT paused_at FROM source_pause WHERE source_id=?", (SCRATCH,)).fetchone()["paused_at"]
c.close()
time.sleep(0.2)
bot_set_paused(SCRATCH, True, time.time() + 6 * 3600)  # re-pause longer
c = sqlite3.connect(DB, timeout=15); c.row_factory = sqlite3.Row
row = c.execute("SELECT paused_at,resume_at FROM source_pause WHERE source_id=?", (SCRATCH,)).fetchone()
c.close()
step("re-pause: paused_at unchanged, resume_at updated",
     abs(row["paused_at"] - first_paused_at) < 1e-6 and row["resume_at"] > first_paused_at + 3600, row)

print("== expired pause NOT shown as active (bot + MA agree) ==")
ma_store.unpause(SCRATCH)
ma_store.pause(SCRATCH, until=time.time() - 1, reason="miniapp")
time.sleep(0.1)
step("expired not active (MA)", ma_store.is_paused(SCRATCH) is False)
step("expired not active (bot)", bot_read_paused(SCRATCH)["paused"] is False)

# cleanup
ma_store.unpause(SCRATCH); bot_set_paused(SCRATCH, False)
import json
json.dump({"results": LOG}, open(os.path.join(_ROOT, "docs", "qa", "3.5.6", "p2_xiface_local.json"), "w"),
          ensure_ascii=False, indent=2)
n = len(LOG); failed = sum(1 for r in LOG if not r["ok"])
print(f"\nALL_DONE n={n} failed={failed}")
sys.exit(1 if failed else 0)
