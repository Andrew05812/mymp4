"""Source health monitoring: per-source status and 24h metrics.

States: Active, Quiet, Paused, Archived, Access lost, Error, Unknown.
A quiet source is NOT treated as loss of access; Quiet only means no new
activity within the configured window.
"""
from __future__ import annotations

import time

ST_ACTIVE = "active"
ST_QUIET = "quiet"
ST_PAUSED = "paused"
ST_ARCHIVED = "archived"
ST_ACCESS_LOST = "access_lost"
ST_ERROR = "error"
ST_UNKNOWN = "unknown"

_ACTIVITY = ("video.found", "video.enqueued", "video.delivered", "video.processed")
_ACCESS = ("source.access_lost",)
_ERROR = ("video.delivery_failed", "video.dead_letter", "telegram.error")


def _q(conn, sql, *args):
    return conn.execute(sql, args).fetchall()


def _last(rows, field="ts"):
    return max((r[field] for r in rows), default=None)


def source_health(database, events, pause_store, sources, *, quiet_seconds=172800):
    """quiet_seconds default 48h (not auto-assigning Quiet to low activity)."""
    now = time.time()
    conn = database.conn
    archived = database.archived_set()
    paused = pause_store.paused_set()
    assigned = database.all_assignments()
    cats = {c["id"]: c["name"] for c in database.list_categories()}
    out = []
    since24 = now - 86400
    for s in sources:
        sid = s.id
        ev = events.latest_for_source(sid, limit=50)
        recents = [e for e in ev if e["ts"] >= now - quiet_seconds]
        act_24 = [e for e in ev if e["ts"] >= since24]
        msgs_24 = len([e for e in act_24 if e["etype"] in _ACTIVITY])
        videos_24 = len([e for e in act_24 if e["etype"] in ("video.enqueued",)])
        delivered_24 = len([e for e in act_24 if e["etype"] == "video.delivered"])
        errs_24 = len([e for e in act_24 if e["etype"] in _ERROR])
        filtered_24 = len([e for e in act_24 if e["etype"] == "video.filtered"])
        last_msg = _last([e for e in ev if e["etype"] in _ACTIVITY])
        last_video = _last([e for e in ev if e["etype"] == "video.enqueued"])
        last_deliv = _last([e for e in ev if e["etype"] == "video.delivered"])
        last_err = _last([e for e in ev if e["etype"] in _ERROR])
        access_lost = any(e["etype"] in _ACCESS for e in recents)
        # status
        if sid in archived:
            status = ST_ARCHIVED
        elif sid in paused:
            status = ST_PAUSED
        elif access_lost:
            status = ST_ACCESS_LOST
        elif errs_24 and not recents:
            status = ST_ERROR
        elif any(e["etype"] in _ACTIVITY for e in recents):
            status = ST_ACTIVE
        elif recents:
            status = ST_ERROR if errs_24 else ST_QUIET
        elif ev:
            status = ST_QUIET
        else:
            status = ST_UNKNOWN
        cat = assigned.get(sid)
        out.append({
            "id": sid, "title": s.title, "username": s.username, "kind": s.kind.value,
            "status": status, "category": cats.get(cat) if cat else None,
            "category_id": cat, "archived": sid in archived, "paused": sid in paused,
            "last_message": last_msg, "last_video": last_video,
            "last_delivery": last_deliv, "last_error": last_err,
            "messages_24h": msgs_24, "videos_24h": videos_24,
            "delivered_24h": delivered_24, "errors_24h": errs_24,
            "filtered_24h": filtered_24, "last_error_ts": last_err,
            "checked_at": now,
        })
    return out


def summarize(health):
    by = {}
    for h in health:
        by[h["status"]] = by.get(h["status"], 0) + 1
    return by
