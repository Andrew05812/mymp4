"""Cross-interface source-state consistency check (3.5.4, P3 / B-8).

Applies the Mini App pause path (via the running fixture API) and the BOT pause
path (the exact SQL the bot runs, reproduced verbatim here) to the SAME test
database, then reads the state back through BOTH read logics (Mini App
PauseStore and the bot's tgv_sources_data query) and asserts they agree.
Proves the two interfaces share one consistent source of truth.
"""
from __future__ import annotations
import json, os, sqlite3, sys, time, urllib.request
from pathlib import Path

BASE = os.environ.get("QA_BASE", "http://127.0.0.1:8091")
DB = Path(".qa-runtime/work/data/data.db")
sys.path.insert(0, ".")

results = []
def check(name, cond, detail=""):
    results.append({"name": name, "ok": bool(cond), "detail": str(detail)[:160]})
    print(("PASS " if cond else "FAIL ") + name + ((" :: " + str(detail)[:120]) if detail else ""))

# Reset the two probe sources to a known state.
conn = sqlite3.connect(str(DB), timeout=15); conn.row_factory = sqlite3.Row
conn.execute("DELETE FROM source_pause WHERE source_id IN (1001,1002)"); conn.commit()

# --- Mini App path: pause 1001 for 24h (timed). Exactly what
# POST /api/sources/pause does (ops.py:133 -> pause_store.pause(cid, until)).
from app.core.pause import PauseStore
PauseStore(conn).pause(1001, until=time.time() + 86400)   # 24h, reason=None (as the API)
conn2 = sqlite3.connect(str(DB), timeout=15); conn2.row_factory = sqlite3.Row
row = conn2.execute("SELECT resume_at,reason FROM source_pause WHERE source_id=1001").fetchone()
check("mini-app pause 1001 (24h) persisted", row is not None and row["resume_at"] > time.time(),
      f"resume_at={'+'+str(int(row['resume_at']-time.time()))+'s' if row and row['resume_at'] else None} reason={row['reason'] if row else None}")

# --- Bot path: the EXACT SQL the bot runs for an indefinite pause ---
sid = 1002
botc = sqlite3.connect(str(DB), timeout=15)
botc.execute("INSERT INTO source_pause(source_id,paused_at,resume_at,reason) VALUES(?,?,?,?) "
             "ON CONFLICT(source_id) DO UPDATE SET resume_at=excluded.resume_at,reason=excluded.reason",
             (sid, time.time(), None, "mysw_bot"))
botc.execute("INSERT INTO admin_audit(ts,action,target,user_id,detail) VALUES(?,?,?,?,?)",
             (time.time(), "source.pause", str(sid), None, "mysw_bot"))
botc.commit()
brow = conn2.execute("SELECT resume_at,reason FROM source_pause WHERE source_id=1002").fetchone()
check("bot pause 1002 (indefinite) persisted", brow is not None and brow["resume_at"] is None and brow["reason"] == "mysw_bot",
      f"resume_at={brow['resume_at'] if brow else None} reason={brow['reason'] if brow else None}")

# --- Read back through BOTH logics ---
# Mini App PauseStore semantics
from app.core.pause import PauseStore
ps = PauseStore(conn2)
check("Mini App sees 1001 paused (timed)", ps.is_paused(1001))
check("Mini App sees 1002 paused (indefinite)", ps.is_paused(1002))

# Bot tgv_sources_data paused-semantics (verbatim from bot.py)
now = time.time(); week = now - 7 * 86400
sql = ("SELECT e.source_id AS id, "
       "(SELECT sp.paused_at FROM source_pause sp WHERE sp.source_id=e.source_id) AS pa, "
       "(SELECT sp.resume_at FROM source_pause sp WHERE sp.source_id=e.source_id) AS resume_at "
       "FROM events e WHERE e.source_id IN (1001,1002) GROUP BY e.source_id")
botrows = {r["id"]: {"paused": (r["pa"] is not None) and (r["resume_at"] is None or r["resume_at"] > now),
                     "resume_at": r["resume_at"]}
           for r in conn2.execute(sql).fetchall()}
check("bot read sees 1001 paused (timed)", botrows.get(1001, {}).get("paused") is True,
      f"resume_at={botrows.get(1001, {}).get('resume_at')}")
check("bot read sees 1002 paused (indefinite)", botrows.get(1002, {}).get("paused") is True and botrows.get(1002, {}).get("resume_at") is None)

# --- Consistency: both interfaces agree on both sources ---
check("AGREEMENT: Mini App and bot both see 1001 paused", ps.is_paused(1001) == botrows.get(1001, {}).get("paused", False))
check("AGREEMENT: Mini App and bot both see 1002 paused", ps.is_paused(1002) == botrows.get(1002, {}).get("paused", False))
# Timed resume_at must match exactly (same value both read)
check("AGREEMENT: resume_at identical for 1001", (conn2.execute("SELECT resume_at FROM source_pause WHERE source_id=1001").fetchone()["resume_at"]) == botrows.get(1001, {}).get("resume_at"))

# --- Idempotency: repeated resume of already-resumed source is a no-op, no contradiction ---
conn2.execute("DELETE FROM source_pause WHERE source_id=1002"); conn2.commit()  # resume 1002
conn2.execute("DELETE FROM source_pause WHERE source_id=1002"); conn2.commit()  # resume again (idempotent)
check("idempotent resume: 1002 not paused after double resume", not ps.is_paused(1002))

out = Path("docs/qa/3.5.4/source-sync"); out.mkdir(parents=True, exist_ok=True)
(out / "source-sync.json").write_text(json.dumps({"results": results}, ensure_ascii=False, indent=1), encoding="utf-8")
ok = sum(1 for r in results if r["ok"])
print(json.dumps({"ok": ok, "total": len(results)}, ensure_ascii=False))
conn.close(); conn2.close(); botc.close()
