"""Multi-account management (3.7.0).

The main account (e.g. @ad4mp4) is just a normal row — there is no special
case in the business logic. Each account has its own id, optional username,
its own Telegram session path, and its own status. Sources carry an
`account_id`, and the UI can filter/group the unified source list by account.

Runtime note: the *live* wiring of N independent Telethon sessions (each with
its own session file, flood budget, and error isolation) is a follow-up that
needs careful handling of device-conflict and session-file security. What is
implemented here and fully tested is the data model, the account lifecycle
(add / disable / re-enable / remove-with-consequences-guard), and the unified
source listing filtered by account — so the UI is real, not a facade.
"""
from __future__ import annotations

import time

DEFAULT_ACCOUNT_ID = 1


class AccountStore:
    def __init__(self, conn) -> None:
        self.conn = conn
        self.conn.row_factory = conn.row_factory if conn.row_factory else None
        self._ensure_primary()

    def _ensure_primary(self) -> None:
        """Guarantee the primary account row exists (id=1) AND is flagged as the
        primary. ``is_primary`` is authoritative here: id=1 is 1, every other
        account is 0. This also heals pre-existing rows (e.g. a row created
        before the is_primary column existed, or the production DB) so the UI
        can show "основной" and correctly hide the delete button on the primary
        (FR-11)."""
        row = self.conn.execute("SELECT id FROM accounts WHERE id=?", (DEFAULT_ACCOUNT_ID,)).fetchone()
        if not row:
            self.conn.execute(
                "INSERT INTO accounts(id, username, status, created_at, last_seen, is_primary) "
                "VALUES (?,?, 'active', ?, ?, 1)",
                (DEFAULT_ACCOUNT_ID, "@ad4mp4", time.time(), time.time()))
        self.conn.execute("UPDATE accounts SET is_primary=1 WHERE id=?", (DEFAULT_ACCOUNT_ID,))
        self.conn.execute("UPDATE accounts SET is_primary=0 WHERE id<>?", (DEFAULT_ACCOUNT_ID,))
        self.conn.commit()

    # -- lifecycle ---------------------------------------------------------
    def add(self, *, username: str | None = None, user_id: int | None = None,
            session_path: str | None = None) -> int:
        cur = self.conn.execute(
            "INSERT INTO accounts(username, user_id, session_path, status, created_at, last_seen) "
            "VALUES (?,?,?, 'active', ?, ?)",
            (username, user_id, session_path, time.time(), time.time()))
        self.conn.commit()
        return int(cur.lastrowid)

    def set_user_id(self, account_id: int, user_id: int | None) -> bool:
        """Store the account's real Telegram user id (set after a successful
        QR login). Never logs the value."""
        cur = self.conn.execute(
            "UPDATE accounts SET user_id=? WHERE id=?", (user_id, account_id))
        self.conn.commit()
        return cur.rowcount > 0

    def set_runtime(self, account_id: int, *, status: str | None = None,
                    last_error: str | None = None, last_connected: float | None = None) -> bool:
        """Persist runtime state back to the account row (connected/error/...)."""
        sets, args = [], []
        if status is not None:
            sets.append("status=?"); args.append(status)
        if last_error is not None:
            sets.append("last_error=?"); args.append(last_error)
        if last_connected is not None:
            sets.append("last_connected=?"); args.append(last_connected)
        if not sets:
            return False
        args.append(account_id)
        cur = self.conn.execute(
            f"UPDATE accounts SET {', '.join(sets)} WHERE id=?", args)
        self.conn.commit()
        return cur.rowcount > 0

    def set_status(self, account_id: int, status: str) -> bool:
        allowed = {"active", "disabled", "error"}
        if status not in allowed:
            raise ValueError(f"bad account status: {status}")
        cur = self.conn.execute(
            "UPDATE accounts SET status=?, last_seen=? WHERE id=?",
            (status, time.time(), account_id))
        self.conn.commit()
        return cur.rowcount > 0

    def disable(self, account_id: int) -> bool:
        return self.set_status(account_id, "disabled")

    def enable(self, account_id: int) -> bool:
        return self.set_status(account_id, "active")

    def get(self, account_id: int) -> dict | None:
        """Public account row — NEVER includes session_path (3.13.0 T5.4):
        API responses must not leak internal file paths."""
        r = self.conn.execute(
            "SELECT id, username, user_id, status, created_at, last_seen, is_primary "
            "FROM accounts WHERE id=?", (account_id,)).fetchone()
        return dict(r) if r else None

    def get_full(self, account_id: int) -> dict | None:
        """Internal (account_manager only): the full row including
        session_path — never returned by an API endpoint."""
        r = self.conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
        return dict(r) if r else None

    def list(self, *, include_disabled: bool = True) -> list[dict]:
        if include_disabled:
            rows = self.conn.execute(
                "SELECT id, username, user_id, status, created_at, last_seen, is_primary "
                "FROM accounts ORDER BY id").fetchall()
        else:
            rows = self.conn.execute(
                "SELECT id, username, user_id, status, created_at, last_seen, is_primary "
                "FROM accounts WHERE status='active' ORDER BY id").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["source_count"] = self.source_count(d["id"])
            out.append(d)
        return out

    # -- removal with consequence guard ------------------------------------
    def source_count(self, account_id: int) -> int:
        # NULL account_id is the primary account (back-compat).
        if account_id == DEFAULT_ACCOUNT_ID:
            n = self.conn.execute(
                "SELECT COUNT(*) FROM sources WHERE account_id IS NULL OR account_id=?",
                (account_id,)).fetchone()[0]
        else:
            n = self.conn.execute(
                "SELECT COUNT(*) FROM sources WHERE account_id=?", (account_id,)).fetchone()[0]
        return int(n)

    def remove(self, account_id: int, *, reassign_sources_to: int | None = None,
               ) -> dict:
        """Remove an account. The primary account (id=1) cannot be removed.

        Consequences are explicit and never silent:
          - history (events) and delivered content are NOT deleted;
          - sources owned by the account are re-assigned to
            `reassign_sources_to` (default: primary) so they are not orphaned;
          - 3.13.0 T5.3: the account's queue tasks are re-assigned to the
            same target — left detached they would fail with "account N is
            not connected" instead of being delivered by the receiving
            account;
          - posts keep their capture-time account_id (provenance); the
            account-aware media resolver (T5.2) skips removed accounts and
            falls back to the other candidates.
        Returns a summary dict so the UI can show what happened.
        """
        if account_id == DEFAULT_ACCOUNT_ID:
            return {"ok": False, "error": "primary account cannot be removed"}
        target = reassign_sources_to or DEFAULT_ACCOUNT_ID
        n_sources = self.source_count(account_id)
        self.conn.execute(
            "UPDATE sources SET account_id=? WHERE account_id=?", (target, account_id))
        n_tasks = self.conn.execute(
            "SELECT COUNT(*) FROM queue WHERE account_id=?", (account_id,)).fetchone()[0]
        self.conn.execute(
            "UPDATE queue SET account_id=? WHERE account_id=?", (target, account_id))
        self.conn.execute("DELETE FROM accounts WHERE id=?", (account_id,))
        self.conn.commit()
        return {"ok": True, "reassigned_sources": n_sources,
                "reassigned_tasks": int(n_tasks), "reassigned_to": target}

    # -- unified source listing --------------------------------------------
    def sources_for_account(self, account_id: int, *, limit: int = 200) -> list[dict]:
        if account_id == DEFAULT_ACCOUNT_ID:
            rows = self.conn.execute(
                "SELECT channel_id, category_id FROM sources "
                "WHERE account_id IS NULL OR account_id=? ORDER BY channel_id LIMIT ?",
                (account_id, limit)).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT channel_id, category_id FROM sources WHERE account_id=? "
                "ORDER BY channel_id LIMIT ?", (account_id, limit)).fetchall()
        return [dict(r) for r in rows]

    def set_source_account(self, source_id: int, account_id: int) -> bool:
        cur = self.conn.execute(
            "UPDATE sources SET account_id=? WHERE channel_id=?", (account_id, source_id))
        self.conn.commit()
        return cur.rowcount > 0
