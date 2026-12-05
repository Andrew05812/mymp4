"""Event history repository for tg-video.

Records discrete, safe, text-only events about sources, videos, the queue
and the system. No binary data, secrets or personal message bodies are ever
stored. The `detail`/`error` fields hold short, log-safe strings.
"""
from __future__ import annotations

import time


# Canonical event type namespaces used across the app.
class Ev:
    SVC_START = "system.start"
    SVC_STOP = "system.stop"
    TELEGRAM_CONNECTED = "telegram.connected"
    TELEGRAM_ERROR = "telegram.error"
    SOURCE_ADDED = "source.added"
    SOURCE_DISCOVERED = "source.discovered"
    SOURCE_ARCHIVED = "source.archived"
    SOURCE_RESTORED = "source.restored"
    SOURCE_PAUSED = "source.paused"
    SOURCE_RESUMED = "source.resumed"
    SOURCE_RECATEGORIZED = "source.recategorized"
    SOURCE_UNASSIGNED = "source.unassigned"
    SOURCE_ACCESS_LOST = "source.access_lost"
    SOURCE_ERROR = "source.error"
    VIDEO_FOUND = "video.found"
    VIDEO_ACCEPTED = "video.accepted"
    VIDEO_ENQUEUED = "video.enqueued"
    VIDEO_FILTERED = "video.filtered"
    VIDEO_DUPLICATE = "video.duplicate"
    VIDEO_PROCESSING = "video.processing"
    VIDEO_PROCESSED = "video.processed"
    VIDEO_DELIVERED = "video.delivered"
    VIDEO_DELIVERY_FAILED = "video.delivery_failed"
    VIDEO_RETRY = "video.retry"
    VIDEO_DEAD_LETTER = "video.dead_letter"
    VIDEO_CANCELLED = "video.cancelled"
    QUEUE_PAUSED = "queue.paused"
    QUEUE_RESUMED = "queue.resumed"
    QUEUE_RECOVERED = "queue.recovered"
    QUEUE_DELETED = "queue.deleted"
    POST_DELETED = "post.deleted"
    BACKUP_CREATED = "backup.created"
    BACKUP_RESTORED = "backup.restored"
    ADMIN_ACTION = "admin.action"
    AI_ANALYSIS = "ai.analysis"


class EventLog:
    """Durable append-only event history over a shared sqlite connection."""

    def __init__(self, conn) -> None:
        self.conn = conn

    def record(self, etype: str, *, source_id: int | None = None,
               source_title: str | None = None, tg_msg_id: int | None = None,
               media_id: str | None = None, queue_task_id: int | None = None,
               dest_chat: int | None = None, status: str | None = None,
               error: str | None = None, correlation: str | None = None,
               detail: str | None = None) -> int:
        """Append one event; returns its id."""
        cur = self.conn.execute(
            "INSERT INTO events(ts, etype, source_id, source_title, tg_msg_id,"
            " media_id, queue_task_id, dest_chat, status, error, correlation, detail)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (time.time(), etype, source_id, source_title, tg_msg_id, media_id,
             queue_task_id, dest_chat, status, error, correlation, detail),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def query(self, *, etype: str | None = None, source_id: int | None = None,
              status: str | None = None, q: str | None = None,
              since: float | None = None, until: float | None = None,
              limit: int = 50, offset: int = 0) -> list[dict]:
        """Paged, filtered history (newest first). `q` searches title/error/detail."""
        where: list[str] = []
        params: list = []
        if etype:
            where.append("etype=?")
            params.append(etype)
        if source_id is not None:
            where.append("source_id=?")
            params.append(source_id)
        if status:
            where.append("status=?")
            params.append(status)
        if q:
            where.append("(source_title LIKE ? OR error LIKE ? OR detail LIKE ?)")
            like = f"%{q}%"
            params += [like, like, like]
        if since is not None:
            where.append("ts>=?")
            params.append(since)
        if until is not None:
            where.append("ts<=?")
            params.append(until)
        sql = "SELECT * FROM events"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
        params += [int(limit), int(offset)]
        rows = self.conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def count(self, *, etype: str | None = None, source_id: int | None = None,
              status: str | None = None, since: float | None = None,
              until: float | None = None) -> int:
        where, params = [], []
        if etype:
            where.append("etype=?")
            params.append(etype)
        if source_id is not None:
            where.append("source_id=?")
            params.append(source_id)
        if status:
            where.append("status=?")
            params.append(status)
        if since is not None:
            where.append("ts>=?")
            params.append(since)
        if until is not None:
            where.append("ts<=?")
            params.append(until)
        sql = "SELECT COUNT(*) FROM events"
        if where:
            sql += " WHERE " + " AND ".join(where)
        return int(self.conn.execute(sql, params).fetchone()[0])

    def distinct_types(self) -> list[str]:
        rows = self.conn.execute(
            "SELECT DISTINCT etype FROM events ORDER BY etype").fetchall()
        return [r["etype"] for r in rows]

    def latest_for_source(self, source_id: int, limit: int = 20) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM events WHERE source_id=? ORDER BY id DESC LIMIT ?",
            (source_id, limit)).fetchall()
        return [dict(r) for r in rows]
