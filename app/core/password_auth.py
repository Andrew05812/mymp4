"""Password-gated access for new Telegram users (3.7.0, security-sensitive).

Design
------
- The password is NEVER stored in plaintext and NEVER logged. Only a salted
  hash is kept (argon2id via `argon2-cffi` when available, otherwise a
  PBKDF2-HMAC-SHA256 with 250k iterations as a stdlib fallback).
- Access state lives in SQLite (`access`, `access_attempts`), so it survives a
  bot restart and is shared across all workers/requests (no in-memory state a
  restart would wipe).
- All timing decisions use the *server* clock (`time.time()`), never client
  input.
- The lockout sequence is fixed and monotonically increasing; after the last
  step the user stays locked (no unbounded brute-force window reopens).

The web-app identity is still proven by `auth.TelemgramAuth` (initData
signature). This module answers the orthogonal question: "has this Telegram
user id unlocked the app, and is the access still valid / not locked out?"
"""
from __future__ import annotations

import hashlib
import hmac
import os
import time

ACCESS_DAYS = 7

# Lockout durations per escalation level (1-based). A level is escalated only
# after every 5 consecutive wrong attempts (ATTEMPTS_PER_LEVEL). Once the last
# level is reached the user stays at the longest lock until a successful login
# or an operator reset (set_password) clears the counter.
LOCKOUT_SEQUENCE = [
    60,        # 1 min
    300,       # 5 min
    600,       # 10 min
    3600,      # 1 hour
    7200,      # 2 hours
    18000,     # 5 hours
    36000,     # 10 hours
    86400,     # 24 hours
    172800,    # 2 days
    604800,    # 7 days
]
MAX_LEVEL = len(LOCKOUT_SEQUENCE)
ATTEMPTS_PER_LEVEL = 5  # one lockout level per 5 consecutive wrong attempts


def lock_level_for(fails: int) -> int:
    """Escalated lockout level (0..MAX_LEVEL) for a consecutive-failure count.

    0 means no lock yet (fewer than 5 consecutive failures). A successful login
    resets the failure counter, which lowers the level again; while a lock is
    active, verify() short-circuits first, so the state cannot be bypassed by
    restart / reopen / new session.
    """
    if fails < ATTEMPTS_PER_LEVEL:
        return 0
    return min(fails // ATTEMPTS_PER_LEVEL, MAX_LEVEL)




# -- hashing ---------------------------------------------------------------
def _argon2():
    try:
        import argon2
        return argon2.PasswordHasher(time_cost=3, memory_cost=65536, parallelism=2)
    except Exception:
        return None


_PH = _argon2()


def hash_password(password: str) -> str:
    """Return a storage-ready hash string. Never raises on empty (uses salt)."""
    if _PH is not None:
        return _PH.hash(password or "")
    # PBKDF2 fallback:  iterations$salt$digest (hex)
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", (password or "").encode("utf-8"), salt, 250_000)
    return f"pbkdf2$250000${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str | None) -> bool:
    """Constant-time compare. Returns False on any mismatch / malformed hash."""
    if not stored:
        return False
    try:
        if stored.startswith("pbkdf2$"):
            _algo, it, salt_hex, digest_hex = stored.split("$")
            salt = bytes.fromhex(salt_hex)
            dk = hashlib.pbkdf2_hmac("sha256", (password or "").encode("utf-8"),
                                     salt, int(it))
            return hmac.compare_digest(dk.hex(), digest_hex)
        if _PH is not None:
            return _PH.verify(stored, password or "")
    except Exception:
        return False
    return False


# -- access state ----------------------------------------------------------
class Access:
    """Password-gated access over a sqlite connection."""

    def __init__(self, conn) -> None:
        self.conn = conn
        self.conn.row_factory = conn.row_factory if conn.row_factory else None
        self._password_hash_key = "auth.password_hash"

    # password management (hash only; never logs the password)
    def set_password(self, password: str) -> None:
        self.conn.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (self._password_hash_key, hash_password(password)))
        # Changing the password clears any active lockout (operator action).
        self.conn.execute("DELETE FROM access_attempts")
        self.conn.commit()

    def _stored_hash(self) -> str | None:
        row = self.conn.execute(
            "SELECT value FROM settings WHERE key=?", (self._password_hash_key,
                                                        )).fetchone()
        return row["value"] if row else None

    def has_password(self) -> bool:
        """True when a password has been configured. Lets the client decide
        whether to gate at all (no password -> open access)."""
        return self._stored_hash() is not None

    def _grant_days(self) -> int:
        row = self.conn.execute(
            "SELECT value FROM settings WHERE key='auth.access_days'").fetchone()
        try:
            return int(row["value"]) if row else ACCESS_DAYS
        except (ValueError, TypeError):
            return ACCESS_DAYS

    # status
    def is_access_granted(self, user_id: int, *, now: float | None = None) -> bool:
        now = now if now is not None else time.time()
        row = self.conn.execute(
            "SELECT expires_at, revoked FROM access WHERE user_id=?", (user_id,
                                                                       )).fetchone()
        if not row or row["revoked"]:
            return False
        return not (row["expires_at"] is None or now >= row["expires_at"])

    def lockout_remaining(self, user_id: int, *, now: float | None = None) -> int:
        """Seconds left in the current lockout (0 if not locked)."""
        now = now if now is not None else time.time()
        row = self.conn.execute(
            "SELECT locked_until FROM access_attempts WHERE user_id=?", (user_id,
                                                                         )).fetchone()
        if not row or not row["locked_until"]:
            return 0
        return max(0, int(row["locked_until"] - now))

    def verify(self, user_id: int, password: str, *,
               now: float | None = None) -> dict:
        """Attempt to authenticate. Returns a status dict:
            {ok, status, remaining, expires_at}
          status in: "granted" | "locked" | "invalid"
        """
        now = now if now is not None else time.time()
        if self.lockout_remaining(user_id, now=now) > 0:
            return {"ok": False, "status": "locked",
                    "remaining": self.lockout_remaining(user_id, now=now),
                    "expires_at": None}
        if not self._stored_hash():
            # No password configured -> treat as not configured (operator must
            # set one). Fail closed, but not as a "wrong password".
            return {"ok": False, "status": "invalid", "remaining": 0,
                    "expires_at": None}
        if verify_password(password, self._stored_hash()):
            expires = now + self._grant_days() * 86400
            self.conn.execute(
                """INSERT INTO access(user_id, granted_at, expires_at, revoked)
                   VALUES (?,?,?,0)
                   ON CONFLICT(user_id) DO UPDATE SET
                     granted_at=excluded.granted_at,
                     expires_at=excluded.expires_at, revoked=0""",
                (user_id, now, expires))
            # Success clears the failure streak.
            self.conn.execute("DELETE FROM access_attempts WHERE user_id=?", (user_id,))
            self.conn.commit()
            return {"ok": True, "status": "granted", "remaining": 0,
                    "expires_at": expires}
        # failure — escalate the lockout level every 5 consecutive wrong
        # attempts. Between levels there is no lock, but the streak is
        # persisted so it survives a restart and cannot be cleared by
        # reopening / a new session. (In production each request holds the
        # database lock, so this read-modify-write is serialized.)
        row = self.conn.execute(
            "SELECT fails FROM access_attempts WHERE user_id=?", (user_id,
                                                                  )).fetchone()
        fails = (row["fails"] + 1) if row else 1
        level = lock_level_for(fails)
        if level <= 0:
            dur = 0  # fewer than 5 consecutive failures: no lock yet
        elif level >= MAX_LEVEL:
            dur = LOCKOUT_SEQUENCE[-1]  # at/over the last level: stay at 7 days
        else:
            dur = LOCKOUT_SEQUENCE[level - 1] if (fails % ATTEMPTS_PER_LEVEL == 0) else 0
        locked_until = now + dur if dur else 0.0
        self.conn.execute(
            """INSERT INTO access_attempts(user_id, fails, locked_until, last_fail_at)
               VALUES (?,?,?,?)
               ON CONFLICT(user_id) DO UPDATE SET
                 fails=excluded.fails, locked_until=excluded.locked_until,
                 last_fail_at=excluded.last_fail_at""",
            (user_id, fails, locked_until, now))
        self.conn.commit()
        return {"ok": False, "status": "invalid", "remaining": int(dur),
                "expires_at": None}

    def revoke(self, user_id: int) -> bool:
        cur = self.conn.execute(
            "UPDATE access SET revoked=1 WHERE user_id=?", (user_id,))
        self.conn.commit()
        return cur.rowcount > 0

    def expires_at(self, user_id: int) -> float | None:
        row = self.conn.execute(
            "SELECT expires_at FROM access WHERE user_id=? AND revoked=0",
            (user_id,)).fetchone()
        return row["expires_at"] if row else None
