"""Durable processing queue for tg-video.

A task is created for each accepted media event and and survives restarts,
crashes and Telegram outages. Uses SQLite as the store, with leases so a
crashed worker's task is re-claimed on startup, explicit retry/backoff and a
dead-letter state. Idempotency is enforced by a unique (source_id, tg_msg_id)
key plus the existing `sent` dedup ledger before any network send.
"""
from __future__ import annotations

import json
import time

from app.core.events import Ev

STATUS_PENDING = "pending"
STATUS_PROCESSING = "processing"
STATUS_SENDING = "sending"
STATUS_SUCCEEDED = "succeeded"
STATUS_RETRY = "retry_wait"
STATUS_FAILED = "failed"
STATUS_UNKNOWN = "delivery_unknown"
STATUS_DEAD_LETTER = "dead_letter"
STATUS_CANCELLED = "cancelled"
# 3.15.6: a task rejected by the rules filter is NOT a delivery. It used to
# be closed as `succeeded`, which made publication_for() (and therefore the
# «только опубликованные» catalog filter and the «Опубликовано» badge) claim
# a delivery that never happened (owner: post 14995). Terminal, prunable and
# delete-safe like the other done states — but honestly distinct.
STATUS_FILTERED = "filtered"

# Statuses that count as "still live" (a new event must not duplicate them).
_ACTIVE = {STATUS_PENDING, STATUS_PROCESSING, STATUS_SENDING, STATUS_RETRY}
# Statuses from which a task may be reset back to pending.
_RECLAIMABLE = {STATUS_FAILED, STATUS_DEAD_LETTER, STATUS_CANCELLED, STATUS_UNKNOWN}

# 3.13.0 T2.2: the statuses a MANUAL retry may reset. Everything else is
# refused with a reason (retry_refusal):
#   - processing / sending — the worker owns the task right now; resetting it
#     under the worker races into a duplicate send;
#   - delivery_unknown — the outcome is unproven; the operator must check the
#     destination and use the explicit verify_and_retry();
#   - succeeded — re-running a delivered task is a duplicate request.
RETRY_SAFE = (STATUS_PENDING, STATUS_RETRY, STATUS_FAILED,
              STATUS_DEAD_LETTER, STATUS_CANCELLED)

_RETRY_REASONS = {
    STATUS_PROCESSING: "task is processing right now",
    STATUS_SENDING: "task is sending (delivery in progress)",
    STATUS_UNKNOWN: ("delivery is unconfirmed; check the destination and "
                     "use verify-retry"),
    STATUS_SUCCEEDED: "task already succeeded (do not re-send)",
}


class Queue:
    def __init__(self, conn, *, eventlog=None, worker_id: str = "w1",
                 max_attempts: int = 3, base_backoff: float = 60.0,
                 lease_seconds: float = 300.0, now_fn=time.time):
        self.conn = conn
        self.events = eventlog
        self.worker_id = worker_id
        self.max_attempts = int(max_attempts)
        self.base_backoff = float(base_backoff)
        self.lease_seconds = float(lease_seconds)
        self._now = now_fn

    # -- helpers ----------------------------------------------------------
    def _now_ts(self) -> float:
        return self._now()

    def _emit(self, etype, **kw):
        if self.events is not None:
            try:
                # 3.13.0 T7.1/T7.2: the destination tag is folded into the
                # event detail (the events schema has no forum/topic columns).
                # Same format as VideoProcessor._emit.
                forum = kw.pop("dest_forum", None)
                topic = kw.pop("dest_topic_id", None)
                if topic is not None or forum is not None:
                    tag = "[dest_topic=" + str(topic)
                    if forum is not None:
                        tag += "; forum=" + str(forum)
                    tag += "]"
                    existing = kw.get("detail") or ""
                    kw["detail"] = (existing + " " + tag) if existing else tag
                self.events.record(etype, **kw)
            except Exception:
                pass

    def _idempotency(self, source_id: int, tg_msg_id: int,
                     correlation: str | None) -> str:
        return correlation or f"{source_id}:{tg_msg_id}"

    # -- enqueue ----------------------------------------------------------
    def enqueue(self, source_id: int, tg_msg_id: int, *,
                grouped_id: int | None = None, media_type: str = "video",
                destination: int | None = None, correlation: str | None = None,
                attempts: int = 0, source_title: str | None = None,
                post_id: int | None = None, account_id: int | None = None) -> tuple[int, bool]:
        """Create a task or return an existing live one. Returns (id, created)."""
        now = self._now_ts()
        idem = self._idempotency(source_id, tg_msg_id, correlation)
        existing = None
        if correlation:
            # Group-level dedup (3.10.1): e.g. album items carry a shared
            # correlation, so the whole group produces ONE queue task.
            existing = self.conn.execute(
                "SELECT id, status FROM queue WHERE idempotency=?",
                (correlation,)).fetchone()
        if existing is None:
            existing = self.conn.execute(
                "SELECT id, status FROM queue WHERE source_id=? AND tg_msg_id=?",
                (source_id, tg_msg_id)).fetchone()
        if existing is not None:
            if existing["status"] in _ACTIVE or existing["status"] == STATUS_SUCCEEDED:
                return int(existing["id"]), False
            # Terminal failure -> reset so it can be retried.
            self.conn.execute(
                "UPDATE queue SET status=?, next_attempt_at=?, attempts=?, "
                "last_error=NULL, lease_until=NULL, lease_owner=NULL WHERE id=?",
                (STATUS_PENDING, now, attempts, int(existing["id"])))
            self.conn.commit()
            self._emit(Ev.VIDEO_ENQUEUED, source_id=source_id, tg_msg_id=tg_msg_id,
                   source_title=source_title, queue_task_id=int(existing["id"]), detail="reclaimed")
            return int(existing["id"]), True
        cur = self.conn.execute(
            "INSERT INTO queue(source_id, tg_msg_id, grouped_id, media_type, "
            "detected_at, enqueued_at, attempts, status, destination, correlation, idempotency, post_id, account_id) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (source_id, tg_msg_id, grouped_id, media_type, now, now, attempts,
             STATUS_PENDING, destination, correlation, idem, post_id, account_id))
        self.conn.commit()
        # `enqueue` is the single authoritative source of the `video.enqueued`
        # lifecycle event (create AND reclaim), mirroring how `fail` is the single
        # source for retry/dead_letter. The handler must NOT emit its own copy:
        # doing so doubled the event on reclaim (one re-detection -> two events).
        self._emit(Ev.VIDEO_ENQUEUED, source_id=source_id, tg_msg_id=tg_msg_id,
                   source_title=source_title, queue_task_id=int(cur.lastrowid), detail="created")
        return int(cur.lastrowid), True

    # -- claim / lifecycle ------------------------------------------------
    def claim(self, worker_id: str | None = None, limit: int = 1) -> list[dict]:
        """Atomically claim up to `limit` due tasks as `processing`."""
        worker = worker_id or self.worker_id
        now = self._now_ts()
        # 3.27.8: reclaim EXPIRED leases before claiming. recover() only ran
        # at startup, so a worker that died without a restart left its tasks
        # in `processing` forever (nobody ever claimed them again). Semantics
        # mirror recover(): processing → pending (safe to redo); sending →
        # delivery_unknown (a send may have reached Telegram — never blindly
        # re-sent). Live leases are untouched.
        self.conn.execute(
            "UPDATE queue SET status=?, lease_until=NULL, lease_owner=NULL, "
            "next_attempt_at=? WHERE status=? "
            "AND lease_until IS NOT NULL AND lease_until<=?",
            (STATUS_PENDING, now, STATUS_PROCESSING, now))
        self.conn.execute(
            "UPDATE queue SET status=?, lease_until=NULL, lease_owner=NULL, "
            "last_error=? WHERE status=? "
            "AND lease_until IS NOT NULL AND lease_until<=?",
            (STATUS_UNKNOWN, "lease expired (worker presumed dead)",
             STATUS_SENDING, now))
        self.conn.commit()
        rows = self.conn.execute(
            "SELECT id FROM queue WHERE status IN (?,?) "
            "AND (next_attempt_at IS NULL OR next_attempt_at<=?) "
            "AND deleted_at IS NULL "
            "ORDER BY id LIMIT ?",
            (STATUS_PENDING, STATUS_RETRY, now, limit)).fetchall()
        if not rows:
            return []
        ids = [int(r["id"]) for r in rows]
        q = ",".join("?" * len(ids))
        self.conn.execute(
            f"UPDATE queue SET status=?, started_at=?, attempts=attempts+1, "
            f"lease_until=?, lease_owner=?, next_attempt_at=NULL WHERE id IN ({q})",
            [STATUS_PROCESSING, now, now + self.lease_seconds, worker] + ids)
        self.conn.commit()
        return self.get_many(ids)

    def get(self, task_id: int) -> dict | None:
        row = self.conn.execute("SELECT * FROM queue WHERE id=?", (task_id,)).fetchone()
        return dict(row) if row else None

    def get_many(self, ids) -> list[dict]:
        if not ids:
            return []
        q = ",".join("?" * len(ids))
        rows = self.conn.execute(f"SELECT * FROM queue WHERE id IN ({q})", ids).fetchall()
        return [dict(r) for r in rows]

    # -- per-destination delivery log (FR-08 multi-Topic) -----------------
    @staticmethod
    def _dest_key(chat_id, forum_id) -> str:
        return f"{chat_id}:{forum_id}"

    def get_delivered_dests(self, task_id: int) -> list:
        row = self.conn.execute(
            "SELECT delivered_dests FROM queue WHERE id=?", (task_id,)).fetchone()
        if not row or row["delivered_dests"] in (None, ""):
            return []
        try:
            v = json.loads(row["delivered_dests"])
            return v if isinstance(v, list) else []
        except (ValueError, TypeError):
            return []

    def set_delivered_dests(self, task_id: int, dests: list) -> None:
        self.conn.execute(
            "UPDATE queue SET delivered_dests=? WHERE id=?",
            (json.dumps([str(d) for d in dests]), task_id))
        self.conn.commit()

    def set_delivered_msg_ids(self, task_id: int, ids: list) -> None:
        """3.15.5: record the delivered message id(s) so the UI can link to
        the published message AND the operator's later caption edits can be
        propagated to Telegram via edit_message. Additive: a failure here
        must never break the delivery bookkeeping."""
        try:
            clean = [int(i) for i in (ids or []) if i]
        except (TypeError, ValueError):
            return  # garbage input: skip silently, delivery stands
        if not clean:
            return
        self.conn.execute(
            "UPDATE queue SET delivered_msg_ids=? WHERE id=?",
            (json.dumps(clean), task_id))
        self.conn.commit()

    def get_delivered_msg_ids(self, task_id: int) -> list:
        row = self.conn.execute(
            "SELECT delivered_msg_ids FROM queue WHERE id=?", (task_id,)).fetchone()
        if not row or row["delivered_msg_ids"] in (None, ""):
            return []
        try:
            v = json.loads(row["delivered_msg_ids"])
            return [int(i) for i in v] if isinstance(v, list) else []
        except (ValueError, TypeError):
            return []

    def repoint_delivery(self, source_id: int, tg_msg_id: int, *,
                         destination: int | None = None,
                         delivered_msg_id: int | None = None,
                         msg_ids: list | None = None) -> bool:
        """3.15.5: point the LATEST succeeded row at a re-published message
        (frame replacement re-sends the album, so the delivered ids change).
        Returns True when a row was updated."""
        row = self.conn.execute(
            "SELECT id FROM queue WHERE source_id=? AND tg_msg_id=? "
            "AND status='succeeded' ORDER BY id DESC LIMIT 1",
            (int(source_id), int(tg_msg_id))).fetchone()
        if row is None:
            return False
        cur = self.conn.execute(
            "UPDATE queue SET destination=COALESCE(?, destination), "
            "delivered_msg_id=COALESCE(?, delivered_msg_id), "
            "delivered_msg_ids=COALESCE(?, delivered_msg_ids) WHERE id=?",
            (destination, delivered_msg_id,
             json.dumps([int(i) for i in msg_ids]) if msg_ids else None,
             row["id"]))
        self.conn.commit()
        return cur.rowcount > 0

    def complete(self, task_id: int, *, destination: int | None = None,
                 delivered_msg_id: int | None = None,
                 topic_id: int | None = None) -> bool:
        now = self._now_ts()
        cur = self.conn.execute(
            "UPDATE queue SET status=?, completed_at=?, destination=COALESCE(?, destination), "
            "delivered_msg_id=COALESCE(?, delivered_msg_id), topic_id=COALESCE(?, topic_id), "
            "lease_until=NULL, lease_owner=NULL, last_error=NULL WHERE id=?",
            (STATUS_SUCCEEDED, now, destination, delivered_msg_id, topic_id, task_id))
        self.conn.commit()
        return self._complete_emit(task_id, cur)

    def filtered(self, task_id: int, *, reason: str | None = None) -> bool:
        """3.15.6: terminal «rejected by the rules filter» state. Distinct
        from `succeeded` so the publication verdicts stay honest."""
        now = self._now_ts()
        cur = self.conn.execute(
            "UPDATE queue SET status=?, completed_at=?, last_error=?, "
            "lease_until=NULL, lease_owner=NULL WHERE id=? "
            "AND status IN (?,?,?)",
            (STATUS_FILTERED, now, (reason or "")[:300] or None, task_id,
             STATUS_PROCESSING, STATUS_SENDING, STATUS_PENDING))
        self.conn.commit()
        ok = cur.rowcount > 0
        if ok:
            row = self.get(task_id)
            self._emit(Ev.VIDEO_PROCESSED, source_id=row.get("source_id"),
                       tg_msg_id=row.get("tg_msg_id"),
                       queue_task_id=task_id, status=STATUS_FILTERED,
                       detail=reason)
        return ok

    def set_topic(self, task_id: int, forum_topic_id: int | None) -> None:
        """3.13.0 T9.3: remember which FORUM topic a row was delivered to
        (routing_mode=topics). The queue UI uses it to name the destination
        Topic and click through to the Topics tab. Legacy rows stay NULL."""
        self.conn.execute("UPDATE queue SET topic_id=? WHERE id=?",
                          (forum_topic_id, task_id))
        self.conn.commit()

    def _complete_emit(self, task_id: int, cur) -> bool:
        ok = cur.rowcount > 0
        if ok:
            row = self.get(task_id)
            self._emit(Ev.VIDEO_PROCESSED, source_id=row.get("source_id"),
                       tg_msg_id=row.get("tg_msg_id"), queue_task_id=task_id,
                       dest_chat=row.get("destination"), status=STATUS_SUCCEEDED)
        return ok

    def fail(self, task_id: int, *, error: str, permanent: bool = False,
             dest_topic_id: int | None = None) -> str:
        row = self.get(task_id)
        now = self._now_ts()
        if row is None:
            return STATUS_FAILED
        attempts = int(row.get("attempts") or 0)
        if permanent or attempts >= self.max_attempts:
            self.conn.execute(
                "UPDATE queue SET status=?, completed_at=?, last_error=?, "
                "lease_until=NULL, lease_owner=NULL WHERE id=?",
                (STATUS_DEAD_LETTER, now, error[:500], task_id))
            new_status = STATUS_DEAD_LETTER
            etype = Ev.VIDEO_DEAD_LETTER
        else:
            backoff = self.base_backoff * (2 ** (attempts - 1))
            self.conn.execute(
                "UPDATE queue SET status=?, next_attempt_at=?, last_error=?, "
                "lease_until=NULL, lease_owner=NULL WHERE id=?",
                (STATUS_RETRY, now + backoff, error[:500], task_id))
            new_status = STATUS_RETRY
            etype = Ev.VIDEO_RETRY
        self.conn.commit()
        self._emit(etype, source_id=row.get("source_id"), tg_msg_id=row.get("tg_msg_id"),
                   queue_task_id=task_id, status=new_status, error=error[:300],
                   dest_topic_id=dest_topic_id)
        return new_status

    # -- delivery state machine -------------------------------------------
    def start_delivery(self, task_id: int, *, operation_id: str | None = None) -> None:
        """Enter the `sending` phase just before the network send."""
        now = self._now_ts()
        op = operation_id or f"{task_id}-{int(now)}"
        self.conn.execute(
            "UPDATE queue SET status=?, operation_id=COALESCE(?, operation_id), "
            "lease_until=? WHERE id=?",
            (STATUS_SENDING, op, now + self.lease_seconds, task_id))
        self.conn.commit()

    def mark_unknown(self, task_id: int, *, reason: str,
                     dest_topic_id: int | None = None) -> bool:
        cur = self.conn.execute(
            "UPDATE queue SET status=?, lease_until=NULL, lease_owner=NULL, "
            "last_error=? WHERE id=?",
            (STATUS_UNKNOWN, reason[:500], task_id))
        self.conn.commit()
        ok = cur.rowcount > 0
        if ok:
            row = self.get(task_id)
            self._emit(Ev.VIDEO_RETRY, source_id=row.get("source_id"),
                       tg_msg_id=row.get("tg_msg_id"), queue_task_id=task_id,
                       status=STATUS_UNKNOWN, error=reason[:200],
                       dest_topic_id=dest_topic_id)
        return ok

    def verify_and_retry(self, task_id: int) -> bool:
        """Operator confirms a delivery_unknown task may be retried.

        STATUS GUARD (product-completion P1): only a task that is CURRENTLY
        `delivery_unknown` may be reset to pending. Without the guard a
        stray call could reset a succeeded/processing/sending task and
        re-send an already-delivered video (duplicate-send incident class
        D-357-2). Returns False for every other state (task missing, still
        succeeded, lease held, ...)."""
        cur = self.conn.execute(
            "UPDATE queue SET status=?, next_attempt_at=?, attempts=0, "
            "last_error=NULL, lease_until=NULL, lease_owner=NULL "
            "WHERE id=? AND status=?",
            (STATUS_PENDING, self._now_ts(), task_id, STATUS_UNKNOWN))
        self.conn.commit()
        return cur.rowcount > 0

    # -- manual operations -----------------------------------------------
    def cancel(self, task_id: int) -> bool:
        cur = self.conn.execute(
            "UPDATE queue SET status=?, completed_at=?, lease_until=NULL, "
            "lease_owner=NULL WHERE id=? AND status IN (?,?)",
            (STATUS_CANCELLED, self._now_ts(), task_id, STATUS_PENDING, STATUS_RETRY))
        self.conn.commit()
        ok = cur.rowcount > 0
        if ok:
            row = self.get(task_id)
            self._emit(Ev.VIDEO_CANCELLED, source_id=row.get("source_id"),
                       tg_msg_id=row.get("tg_msg_id"), queue_task_id=task_id)
        return ok

    # Statuses that are safe to delete immediately (not mid-irreversible send).
    DELETE_SAFE = (STATUS_PENDING, STATUS_RETRY, STATUS_FAILED,
                   STATUS_DEAD_LETTER, STATUS_CANCELLED, STATUS_SUCCEEDED,
                   STATUS_FILTERED)
    # Statuses where deletion is unsafe without an explicit, synchronized force
    # (the task may be actively being delivered right now).
    DELETE_RISKY = (STATUS_PROCESSING, STATUS_SENDING, STATUS_UNKNOWN)

    def delete(self, task_id: int, *, force: bool = False) -> dict:
        """Soft-delete a queue task from the active view.

        Returns a dict describing the outcome:
          {"ok": bool, "status": "deleted"|"already_gone"|"refused",
           "reason": str|None, "id": task_id}

        - Safe states (pending/retry/failed/dead_letter/cancelled/succeeded) are
          soft-deleted immediately; the underlying row and its history events are
          preserved (only `deleted_at` is set, and list/claim/counts skip it).
        - Risky states (processing/sending/delivery_unknown) are refused unless
          `force=True`. Even then we only clear the lease and hide the row; the
          caller is responsible for coordinating with the worker (a task that is
          truly mid-send is moved to delivery_unknown by recovery, never blindly
          re-sent). We never delete the row hard and never touch `events`.
        """
        row = self.get(task_id)
        if row is None or row.get("deleted_at") is not None:
            return {"ok": True, "status": "already_gone", "reason": None, "id": task_id}
        status = row.get("status")
        if status in self.DELETE_RISKY and not force:
            return {"ok": False, "status": "refused", "id": task_id,
                    "reason": f"task is {status}; confirm to force delete"}
        self.conn.execute(
            "UPDATE queue SET deleted_at=?, lease_until=NULL, lease_owner=NULL "
            "WHERE id=?", (self._now_ts(), task_id))
        self.conn.commit()
        self._emit(Ev.QUEUE_DELETED, source_id=row.get("source_id"),
                   tg_msg_id=row.get("tg_msg_id"), queue_task_id=task_id,
                   status="deleted", detail=f"was {status}" + (" (forced)" if force else ""))
        return {"ok": True, "status": "deleted", "reason": None, "id": task_id}

    def delete_many(self, task_ids, *, force: bool = False) -> list[dict]:
        return [self.delete(t, force=force) for t in task_ids]

    def retry(self, task_id: int) -> bool:
        """Reset ONE task to pending, but ONLY from a RETRY_SAFE status.

        The status guard is part of the UPDATE itself, so a concurrent worker
        that moves the task into processing/sending between the check and the
        reset wins — the update touches nothing. See retry_refusal() for the
        human-readable refusal reason.
        """
        q = ",".join("?" * len(RETRY_SAFE))
        cur = self.conn.execute(
            f"UPDATE queue SET status=?, next_attempt_at=?, attempts=0, "
            f"last_error=NULL, lease_until=NULL, lease_owner=NULL "
            f"WHERE id=? AND deleted_at IS NULL AND status IN ({q})",
            [STATUS_PENDING, self._now_ts(), task_id, *RETRY_SAFE])
        self.conn.commit()
        return cur.rowcount > 0

    def retry_refusal(self, task_id: int) -> str | None:
        """3.13.0 T2.2: None if a manual retry is allowed, else the reason.

        Call it before retry()/retry_many() to give the operator (and the UI
        toast) an actionable message instead of a silent no-op or a blind
        reset.
        """
        row = self.get(task_id)
        if row is None or row.get("deleted_at") is not None:
            return "task not found"
        status = row.get("status")
        if status in RETRY_SAFE:
            return None
        return _RETRY_REASONS.get(status, f"task is {status}")

    def retry_many(self, task_ids) -> dict:
        """Bulk manual retry with per-task verdicts (3.13.0 T2.2).

        Returns {"applied": [ids...], "rejected": [{"id", "reason"}, ...]} —
        refused tasks are reported, never silently skipped or blindly reset.
        """
        applied, rejected = [], []
        for tid in (int(t) for t in (task_ids or [])):
            reason = self.retry_refusal(tid)
            if reason is None:
                if self.retry(tid):
                    applied.append(tid)
                else:
                    rejected.append({"id": tid,
                                     "reason": "status changed during operation"})
            else:
                rejected.append({"id": tid, "reason": reason})
        return {"applied": applied, "rejected": rejected}

    def retry_all(self, statuses=(STATUS_FAILED, STATUS_DEAD_LETTER)) -> int:
        cur = self.conn.execute(
            "UPDATE queue SET status=?, next_attempt_at=?, attempts=0, "
            "last_error=NULL WHERE status IN (" + ",".join("?" * len(statuses)) + ")",
            [STATUS_PENDING, self._now_ts(), *statuses])
        self.conn.commit()
        return cur.rowcount

    def set_paused(self, paused: bool) -> None:
        self.conn.execute(
            "INSERT INTO settings(key,value) VALUES('queue_paused',?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            ("1" if paused else "0",))
        self.conn.commit()

    def is_paused(self) -> bool:
        row = self.conn.execute(
            "SELECT value FROM settings WHERE key='queue_paused'").fetchone()
        return bool(row and row["value"] == "1")

    # -- recovery ---------------------------------------------------------
    def recover(self, *, reclaim_processing: bool = True) -> dict:
        now = self._now_ts()
        counts = {"processing": 0, "retry_wait": 0}
        if reclaim_processing:
            cur = self.conn.execute(
                "UPDATE queue SET status=?, lease_until=NULL, lease_owner=NULL, "
                "next_attempt_at=? WHERE status=?",
                (STATUS_PENDING, now, STATUS_PROCESSING))
            counts["processing"] = cur.rowcount
        # Tasks stuck in the delivery phase: we cannot prove whether Telegram
        # received them -> delivery_unknown (never blindly re-sent).
        cur = self.conn.execute(
            "UPDATE queue SET status=?, lease_until=NULL, lease_owner=NULL, "
            "last_error=? WHERE status=?",
            (STATUS_UNKNOWN, "result unconfirmed after restart", STATUS_SENDING))
        counts["sending"] = cur.rowcount
        cur = self.conn.execute(
            "UPDATE queue SET status=?, next_attempt_at=NULL WHERE status=? "
            "AND next_attempt_at<=?", (STATUS_PENDING, STATUS_RETRY, now))
        counts["retry_wait"] = cur.rowcount
        self.conn.commit()
        if self.events is not None and (counts["processing"] or counts["retry_wait"]):
            self._emit(Ev.QUEUE_RECOVERED,
                       detail=f"processing={counts['processing']} retry={counts['retry_wait']}")
        return counts

    # -- monitoring -------------------------------------------------------
    def counts(self) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT status, COUNT(*) n FROM queue WHERE deleted_at IS NULL "
            "GROUP BY status").fetchall()
        out = {STATUS_PENDING: 0, STATUS_PROCESSING: 0, STATUS_SENDING: 0,
               STATUS_SUCCEEDED: 0, STATUS_RETRY: 0, STATUS_FAILED: 0,
               STATUS_UNKNOWN: 0, STATUS_DEAD_LETTER: 0, STATUS_CANCELLED: 0,
               STATUS_FILTERED: 0}
        for r in rows:
            out[r["status"]] = int(r["n"])
        return out

    def throughput(self) -> dict:
        """3.25.0 (owner: "why are there SO MANY tasks in work?!"): honest
        delivery speed + drain estimate so a slow-but-alive pipeline cannot
        masquerade as a stuck one. Rate = successes per hour over the last
        24 h; eta = in-work backlog / rate."""
        now = self._now_ts()
        done24 = self.conn.execute(
            "SELECT COUNT(*) n FROM queue WHERE status=? AND deleted_at IS NULL "
            "AND completed_at IS NOT NULL AND completed_at>?",
            (STATUS_SUCCEEDED, now - 86400)).fetchone()["n"]
        in_work = sum(
            int(self.conn.execute(
                "SELECT COUNT(*) n FROM queue WHERE status=? "
                "AND deleted_at IS NULL", (s,)).fetchone()["n"])
            for s in (STATUS_PENDING, STATUS_PROCESSING, STATUS_SENDING,
                      STATUS_RETRY))
        rate_h = int(done24) / 24.0
        eta_h = (in_work / rate_h) if rate_h > 0 else None
        return {"done_24h": int(done24), "rate_h": round(rate_h, 2),
                "in_work": in_work,
                "eta_h": (round(eta_h, 1) if eta_h is not None else None)}

    def stale_inflight(self) -> dict:
        """In-flight (processing/sending) tasks whose lease has expired.

        A task is claimed with a lease (`lease_until`); the worker must complete
        it, fail it (-> retry/dead-letter), or have it reclaimed before the lease
        expires. A task still sitting in processing/sending *past* `lease_until`
        means the worker did not make progress on it: the process died (recovered
        on the next start by `recover()`) or the worker is stuck on a hung batch.
        Surfacing this count is what keeps a stalled pipeline from masquerading as
        "everything is fine" (a live process can still have a wedged worker).
        """
        now = self._now_ts()
        rows = self.conn.execute(
            "SELECT status, COUNT(*) n FROM queue "
            "WHERE status IN (?,?) AND deleted_at IS NULL "
            "AND lease_until IS NOT NULL AND lease_until < ? "
            "GROUP BY status",
            (STATUS_PROCESSING, STATUS_SENDING, now)).fetchall()
        processing = sending = 0
        for r in rows:
            if r["status"] == STATUS_PROCESSING:
                processing = int(r["n"])
            else:
                sending = int(r["n"])
        return {"processing": processing, "sending": sending,
                "total": processing + sending}

    def list(self, *, status: str | None = None, limit: int = 50,
             offset: int = 0, post_id: int | None = None) -> list[dict]:
        where, params = ["deleted_at IS NULL"], []
        if status:
            # 3.15.3: a COMMA-SEPARATED status list filters with IN (...) —
            # the queue UI's «только ошибки» view needs several statuses at
            # once (dead_letter,failed,delivery_unknown) in ONE consistent
            # page instead of client-side filtering of a partial page.
            parts = [s.strip() for s in str(status).split(",") if s.strip()]
            if len(parts) > 1:
                where.append("status IN ({})".format(",".join("?" for _ in parts)))
                params.extend(parts)
            else:
                where.append("status=?"); params.append(parts[0] if parts else status)
        if post_id is not None:
            where.append("post_id=?"); params.append(int(post_id))
        sql = "SELECT * FROM queue"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
        params += [int(limit), int(offset)]
        rows = self.conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def publication_for(self, source_id: int, tg_msg_id: int) -> dict | None:
        """3.15.3: the DELIVERED verdict for a captured post (or None).

        The posts catalog asks the queue's own record — never a second,
        possibly divergent notion of «опубликован» — for (destination,
        delivered_msg_id) so the UI can filter and link to the published
        message honestly."""
        row = self.conn.execute(
            "SELECT status, destination, delivered_msg_id, delivered_msg_ids "
            "FROM queue "
            "WHERE source_id=? AND tg_msg_id=? AND status='succeeded' "
            "ORDER BY id DESC LIMIT 1",
            (int(source_id), int(tg_msg_id))).fetchone()
        d = dict(row) if row is not None else None
        if d is not None and not d.get("delivered_msg_id"):
            # 3.15.5: historical topic-path rows stored no delivered_msg_id;
            # fall back to the first recorded group id when present.
            try:
                ids = json.loads(d.get("delivered_msg_ids") or "")
                if isinstance(ids, list) and ids:
                    d["delivered_msg_id"] = int(ids[0])
            except (ValueError, TypeError):
                pass
        return d

    def prune(self, keep: int = 5000) -> int:
        """Delete oldest terminal rows beyond `keep` per status."""
        total = 0
        for status in (STATUS_SUCCEEDED, STATUS_FAILED, STATUS_DEAD_LETTER,
                       STATUS_CANCELLED, STATUS_FILTERED):
            cur = self.conn.execute(
                "DELETE FROM queue WHERE status=? AND id NOT IN ("
                "SELECT id FROM queue WHERE status=? ORDER BY id DESC LIMIT ?)",
                (status, status, keep))
            total += cur.rowcount
        self.conn.commit()
        return total
