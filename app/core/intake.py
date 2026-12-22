"""Intake-error journal (product-completion, FR-02).

FR-02 requires that a message which FAILED to become a queue task (capture
error, enqueue error, routing error) is not lost in the logs: the operator
must see it in the UI, understand the cause, dismiss it, or safely re-add it
when re-adding is possible.

Before this module every intake failure was a bare ``log.exception`` — the
operator could not see it, filter it, retry it, or clean it up.

Design (additive, schema v14):

* ``intake_errors`` table — one row per (source, message, stage) while OPEN;
  repeat failures of the same triple update the row (occurrences++, new
  error text) instead of piling duplicates.
* ``record()`` never raises — the journal itself must not break intake.
* ``retry()`` is SAFE BY CONSTRUCTION (implemented by the caller in app.py):
  - ``stage='queue_enqueue'`` → re-enqueue with the recorded parameters
    (pure DB work, no Telegram calls);
  - ``stage='capture'`` → re-run capture of the recorded message through the
    owning account's client; only when the message is still fetchable.
  Both mark the row ``retried`` on success and update the row on failure.
* Secrets are never stored: only exception class + truncated message + a
  small JSON context of ids/flags.
"""
from __future__ import annotations

import json
import logging
import time
from typing import Any

from app.core.tx import AtomicOp

log = logging.getLogger("mymp4.intake")

INTAKE_ERRORS_SQL = """
CREATE TABLE IF NOT EXISTS intake_errors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL NOT NULL,
    last_seen_at REAL NOT NULL,
    source_id INTEGER,
    source_title TEXT,
    tg_msg_id INTEGER,
    account_id INTEGER,
    stage TEXT NOT NULL,
    error_class TEXT,
    error_text TEXT,
    detail TEXT,
    occurrences INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'open',
    resolved_at REAL,
    resolution TEXT
);
CREATE INDEX IF NOT EXISTS idx_intake_status ON intake_errors(status);
CREATE INDEX IF NOT EXISTS idx_intake_source ON intake_errors(source_id, tg_msg_id);
"""

STATUS_OPEN = "open"
STATUS_RETRIED = "retried"
STAGE_CAPTURE = "capture"
STAGE_ENQUEUE = "queue_enqueue"

_MAX_TEXT = 500


class IntakeErrorStore:
    def __init__(self, conn) -> None:
        self.conn = conn

    # -- recording ---------------------------------------------------------
    def record(self, *, stage: str, source_id: int | None,
               tg_msg_id: int | None, exc: BaseException,
               source_title: str | None = None, account_id: int | None = None,
               detail: dict | None = None) -> int:
        """Journal one intake failure. NEVER raises (best-effort journal).

        TRANSACTION OWNERSHIP CONTRACT (FINAL TRANSACTION OWNERSHIP PASS):
        one record is atomic and runs inside its own savepoint — this method
        NEVER calls a global commit()/rollback():

        - clean connection (every production call site: the capture-failure
          path journals AFTER the failed operation's savepoint was already
          rolled back) — the top-level RELEASE commits the record, so the
          journal entry is immediately durable exactly as before;
        - inside a CALLER's open transaction — the record JOINS that
          transaction: it becomes durable only when the caller commits, and
          a caller rollback discards it together with the caller's own
          work. The journal never commits, never destroys, and never
          outlives a transaction it does not own. Independent durability
          inside a foreign transaction would require a second writer
          connection (SQLITE_BUSY risk against the caller's write lock) —
          deliberately NOT chosen; the honest contract is composition.
        """
        try:
            now = time.time()
            etext = (str(exc) or exc.__class__.__name__)[:_MAX_TEXT]
            eclass = exc.__class__.__name__
            djson = json.dumps(detail or {}, ensure_ascii=False)[:1000]
            with AtomicOp(self.conn, "tgv_intake_record"):
                cur = self.conn.execute(
                    "SELECT id FROM intake_errors "
                    "WHERE status='open' AND source_id IS ? AND tg_msg_id IS ? "
                    "AND stage=?",
                    (source_id, tg_msg_id, stage))
                row = cur.fetchone()
                if row:
                    self.conn.execute(
                        "UPDATE intake_errors SET last_seen_at=?, "
                        "occurrences=occurrences+1, error_class=?, error_text=?, "
                        "detail=? WHERE id=?",
                        (now, eclass, etext, djson, int(row["id"])))
                    return int(row["id"])
                cur = self.conn.execute(
                    "INSERT INTO intake_errors(created_at, last_seen_at, source_id, "
                    " source_title, tg_msg_id, account_id, stage, error_class, "
                    " error_text, detail, status) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (now, now, source_id, source_title, tg_msg_id, account_id,
                     stage, eclass, etext, djson, STATUS_OPEN))
                return int(cur.lastrowid)
        except Exception:  # journal must never break the pipeline
            log.exception("intake_errors.record failed (stage=%s)", stage)
            return -1

    # -- queries -----------------------------------------------------------
    def list(self, include_resolved: bool = False, limit: int = 100) -> list[dict]:
        q = "SELECT i.* FROM intake_errors i "
        params: list[Any] = []
        if not include_resolved:
            q += "WHERE i.status='open' "
        q += "ORDER BY i.last_seen_at DESC LIMIT ?"
        params.append(int(limit))
        try:
            return [dict(r) for r in self.conn.execute(q, params).fetchall()]
        except Exception:
            log.exception("intake_errors.list failed")
            return []

    def get(self, error_id: int) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM intake_errors WHERE id=?",
            (int(error_id),)).fetchone()
        return dict(row) if row else None

    def open_count(self) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) c FROM intake_errors WHERE status='open'").fetchone()
        return int(row["c"]) if row else 0

    # -- resolution --------------------------------------------------------
    def dismiss(self, error_id: int, *, by: str = "operator") -> bool:
        cur = self.conn.execute(
            "UPDATE intake_errors SET status='resolved', resolved_at=?, "
            "resolution=? WHERE id=? AND status='open'",
            (time.time(), by, int(error_id)))
        self.conn.commit()
        return cur.rowcount > 0

    def mark_retried(self, error_id: int, *, by: str = "retry") -> bool:
        cur = self.conn.execute(
            "UPDATE intake_errors SET status='retried', resolved_at=?, "
            "resolution=? WHERE id=? AND status='open'",
            (time.time(), by, int(error_id)))
        self.conn.commit()
        return cur.rowcount > 0