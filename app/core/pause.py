"""Source pause state: a temporary suspension distinct from archiving.

Paused sources stay in the main list but are not processed; the pause is
persisted and may be indefinite or until a given time. Expired pauses are
cleared lazily (on check) and on startup.
"""
from __future__ import annotations

import time

PAUSE_INDEFINITE = None


class PauseStore:
    def __init__(self, conn) -> None:
        self.conn = conn

    def pause(self, source_id: int, *, until: float | None = None,
              reason: str | None = None) -> None:
        self.conn.execute(
            "INSERT INTO source_pause(source_id, paused_at, resume_at, reason) "
            "VALUES(?,?,?,?) ON CONFLICT(source_id) DO UPDATE SET "
            "resume_at=excluded.resume_at, reason=excluded.reason",
            (source_id, time.time(), until, reason))
        self.conn.commit()

    def unpause(self, source_id: int) -> None:
        self.conn.execute("DELETE FROM source_pause WHERE source_id=?", (source_id,))
        self.conn.commit()

    def _expire_due(self, now: float | None = None) -> None:
        now = now or time.time()
        self.conn.execute(
            "DELETE FROM source_pause WHERE resume_at IS NOT NULL AND resume_at<=?",
            (now,))
        self.conn.commit()

    def is_paused(self, source_id: int, now: float | None = None) -> bool:
        self._expire_due(now)
        row = self.conn.execute(
            "SELECT resume_at FROM source_pause WHERE source_id=?", (source_id,)).fetchone()
        if row is None:
            return False
        if row["resume_at"] is None:
            return True
        return row["resume_at"] > (now or time.time())

    def paused_set(self) -> set[int]:
        self._expire_due()
        rows = self.conn.execute("SELECT source_id FROM source_pause").fetchall()
        return {int(r["source_id"]) for r in rows}

    def list_paused(self) -> list[dict]:
        self._expire_due()
        rows = self.conn.execute(
            "SELECT * FROM source_pause ORDER BY paused_at").fetchall()
        return [dict(r) for r in rows]

    def resume_at(self, source_id: int) -> float | None:
        row = self.conn.execute(
            "SELECT resume_at FROM source_pause WHERE source_id=?", (source_id,)).fetchone()
        return row["resume_at"] if row else None
