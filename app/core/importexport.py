"""Configuration import/export for tg-video (JSON + CSV, no secrets)."""
from __future__ import annotations

import csv
import io
import time

EXPORT_VERSION = 1


def export_json(database, pause_store) -> dict:
    return {
        "version": EXPORT_VERSION,
        "exported_at": time.time(),
        "categories": database.list_categories(),
        "sources": [{"channel_id": c, "category_id": a}
                    for c, a in database.all_assignments().items()],
        "source_settings": [dict(r) for r in database.conn.execute(
            "SELECT * FROM source_settings").fetchall()],
        "category_settings": [dict(r) for r in database.conn.execute(
            "SELECT * FROM category_settings").fetchall()],
        "pauses": pause_store.list_paused(),
        # 3.15.1 security: the export NEVER carries auth material. `secret.*`
        # was already excluded; `auth.*` holds the Argon2id password hash and
        # the gate flag — exporting either let any granted user take the hash
        # offline (and re-import it elsewhere). Only routing/config settings
        # belong in a portable config file.
        "settings": {k: v for k, v in database.all_settings().items()
                     if not k.startswith("secret.")
                     and not k.startswith("auth.")},
    }


def export_csv(database) -> str:
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["channel_id", "category_id"])
    for cid, cat in database.all_assignments().items():
        w.writerow([cid, cat])
    return out.getvalue()


def _validate(payload: dict) -> str | None:
    if not isinstance(payload, dict):
        return "payload is not an object"
    if payload.get("version") != EXPORT_VERSION:
        return "unsupported version"
    if not isinstance(payload.get("categories"), list):
        return "missing categories"
    if not isinstance(payload.get("sources"), list):
        return "missing sources"
    return None


_RULE_COLS = ["allow_video", "allow_video_note", "allow_animation", "allow_photo",
              "allow_document", "allow_album", "allow_text", "min_duration", "max_duration",
              "min_size", "max_size", "min_resolution", "max_resolution",
              "include_keywords", "exclude_keywords", "keyword_mode",
              "caption_mode", "caption_template", "inherit_rules"]


def _upsert_rules(conn, table, pk, pk_val, row: dict) -> None:
    present = [c for c in _RULE_COLS if c in row]
    if not present:
        return
    values = [row[c] for c in present]
    col_sql = ",".join(present)
    place = ",".join("?" * len(present))
    up = ",".join(f"{c}=excluded.{c}" for c in present)
    conn.execute(
        f"INSERT INTO {table}({pk},{col_sql}) VALUES(?,{place}) "
        f"ON CONFLICT({pk}) DO UPDATE SET {up}", [pk_val] + values)


def apply_import(database, payload: dict) -> dict:
    err = _validate(payload)
    if err:
        raise ValueError(err)
    conn = database.conn
    result = {"added": 0, "updated": 0, "skipped": 0, "conflicts": 0, "errors": 0}
    conn.execute("BEGIN IMMEDIATE")
    try:
        cat_map = {}
        for c in payload.get("categories", []):
            name = (c.get("name") or "").strip()
            if not name:
                continue
            row = conn.execute("SELECT id FROM categories WHERE name=?", (name,)).fetchone()
            if row:
                cat_map[int(c["id"])] = int(row["id"])
                result["conflicts"] += 1
                continue
            cur = conn.execute(
                "INSERT INTO categories(name,topic_id,min_seconds) VALUES(?,?,?)",
                (name, int(c.get("topic_id", 0)), int(c.get("min_seconds", 30) or 0)))
            cat_map[int(c["id"])] = int(cur.lastrowid)
            result["added"] += 1
        for s in payload.get("sources", []):
            cat = s.get("category_id")
            if cat is None or int(cat) not in cat_map:
                result["skipped"] += 1
                continue
            conn.execute(
                "INSERT INTO sources(channel_id,category_id) VALUES(?,?) "
                "ON CONFLICT(channel_id) DO UPDATE SET category_id=excluded.category_id",
                (int(s["channel_id"]), cat_map[int(cat)]))
            result["updated"] += 1
        for row in payload.get("source_settings", []):
            sid = int(row.get("source_id", 0))
            if sid:
                _upsert_rules(conn, "source_settings", "source_id", sid, row)
        for row in payload.get("category_settings", []):
            cid = int(row.get("category_id", 0))
            if cid in cat_map:
                _upsert_rules(conn, "category_settings", "category_id", cat_map[cid], row)
        for p in payload.get("pauses", []):
            conn.execute(
                "INSERT INTO source_pause(source_id,paused_at,resume_at,reason) "
                "VALUES(?,?,?,?) ON CONFLICT(source_id) DO UPDATE SET "
                "resume_at=excluded.resume_at, reason=excluded.reason",
                (int(p["source_id"]), p.get("paused_at", time.time()),
                 p.get("resume_at"), p.get("reason")))
        # 3.15.1 security: an import must NEVER write auth material. Without
        # this filter a crafted payload could replace `auth.password_hash`
        # (taking over the Mini App) or flip `auth.gate_enabled` off — from
        # any granted user, not just the owner.
        for k, v in (payload.get("settings") or {}).items():
            if str(k).startswith("auth.") or str(k).startswith("secret."):
                continue
            conn.execute(
                "INSERT INTO settings(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, str(v)))
        conn.commit()
    except Exception as exc:
        conn.rollback()
        result["errors"] += 1
        result["error"] = str(exc)[:300]
    return result
