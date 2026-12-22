"""Password-gated access for new Telegram users (3.7.0, security-sensitive).

Design
------
- The password is NEVER stored in plaintext and NEVER logged. NEW hashes are
  created EXCLUSIVELY with argon2id via `argon2-cffi` (3.14.3 fail-closed
  policy): if the library is unavailable, hash creation raises
  `PasswordHashingUnavailable` — there is NO silent PBKDF2 fallback for new
  passwords. Legacy PBKDF2-HMAC-SHA256 (250k) hashes created by older
  versions are still VERIFIED (stdlib), but never re-created. Verifying an
  argon2id hash without the library raises `PasswordHashingUnavailable`
  (a distinct "algorithm unavailable" state, never a silent wrong-password).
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
class PasswordHashingUnavailable(RuntimeError):
    """Raised when the hashing algorithm required for an operation is not
    available in this process (3.14.3 fail-closed policy).

    - NEW password hashing without argon2-cffi: REFUSED (no PBKDF2 downgrade).
    - Verifying an argon2id hash without argon2-cffi: a distinct
      'algorithm unavailable' state — NOT silently 'wrong password'.

    The message never contains the password, the hash, or any key material.
    """


def _argon2():
    try:
        import argon2
        return argon2.PasswordHasher(time_cost=3, memory_cost=65536, parallelism=2)
    except Exception:
        return None


_PH = _argon2()


def hash_password(password: str) -> str:
    """Return a storage-ready Argon2id hash. FAILS CLOSED (3.14.3):
    raises PasswordHashingUnavailable when argon2-cffi is unavailable --
    there is no PBKDF2 fallback for NEW passwords."""
    if _PH is None:
        raise PasswordHashingUnavailable(
            "argon2-cffi unavailable; refusing to create a non-Argon2id hash")
    return _PH.hash(password or "")


def make_legacy_pbkdf2_hash(password: str) -> str:
    """Create a LEGACY-format hash (pbkdf2$iterations$salt$digest, hex).

    Only for backwards-compatibility test fixtures and one-off migration
    tooling; production password operations must use hash_password().
    Kept here (stdlib-only) so old PBKDF2 hashes remain verifiable after
    upgrades from 3.7.x/3.14.2-era installations."""
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", (password or "").encode("utf-8"), salt, 250_000)
    return f"pbkdf2$250000${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str | None) -> bool:
    """Constant-time compare. Returns False on mismatch / malformed hash.

    Legacy pbkdf2$ hashes: always verifiable (stdlib), independent of
    argon2-cffi. An argon2id hash WITHOUT the library raises
    PasswordHashingUnavailable (algorithm-unavailable state, not False).
    """
    if not stored:
        return False
    if stored.startswith("pbkdf2$"):
        try:
            _algo, it, salt_hex, digest_hex = stored.split("$")
            salt = bytes.fromhex(salt_hex)
            dk = hashlib.pbkdf2_hmac("sha256", (password or "").encode("utf-8"),
                                     salt, int(it))
            return hmac.compare_digest(dk.hex(), digest_hex)
        except Exception:
            return False  # malformed legacy hash: reject, never crash
    if _PH is None:
        raise PasswordHashingUnavailable(
            "argon2-cffi unavailable; cannot verify an Argon2id hash")
    try:
        return _PH.verify(stored, password or "")
    except Exception:
        # argon2-cffi raises for wrong passwords AND for malformed input;
        # both are 'not accepted'. The library-unavailable case is handled
        # above (raised before this block), so nothing is masked here.
        return False


# -- access state ----------------------------------------------------------
class Access:
    """Password-gated access over a sqlite connection."""

    def __init__(self, conn, *, owner_id: int | None = None,
                 open_access: bool = True) -> None:
        self.conn = conn
        self.conn.row_factory = conn.row_factory if conn.row_factory else None
        self._password_hash_key = "auth.password_hash"
        # 3.7.5: the owner (OWNER_ID) is implicit and always allowed. When None
        # (legacy single-password mode / unit tests) the allow-list is not
        # enforced and the historical behavior is preserved.
        self.owner_id = int(owner_id) if owner_id is not None else None
        # 3.9.0 / FR-10: when open_access (default True) ANY Telegram identity
        # proven by a valid WebApp initData may attempt the shared password and
        # earn a grant -- no pre-allow-listing required. The allow-list then
        # acts as an *explicit* control: a user marked 'revoked' is blocked, an
        # 'allowed' row is honored, and users who authenticate are auto-logged
        # so the owner can see and manage them. open_access=False restores the
        # legacy locked-down model (only pre-listed 'allowed' users pass).
        self.open_access = bool(open_access)

    def is_allowed(self, user_id: int, *, now: float | None = None) -> bool:
        """May this user even attempt access (before the password is compared)?

        - No owner configured (legacy): always True.
        - The owner: always True (never loses access).
        - An explicit ``allowed_users`` row always takes effect: 'allowed' ->
          True, 'revoked' -> False (explicit revocation blocks even with the
          correct password).
        - No explicit row: ``open_access`` decides (default True -> any
          authenticated Telegram id may try the shared password; False -> the
          legacy locked-down require a pre-listed 'allowed' row).

        The real authorization is the password grant; this only decides whether
        the password gate is even reachable, so identity is always proven by
        the initData signature upstream (a random id cannot just be tried).
        """
        if self.owner_id is None:
            return True
        if user_id == self.owner_id:
            return True
        row = self.conn.execute(
            "SELECT status FROM allowed_users WHERE user_id=?", (user_id,)).fetchone()
        if row is not None:
            return row["status"] == "allowed"
        return self.open_access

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

    def set_access_days(self, days: int) -> dict:
        """Set how long a granted access lasts (owner action).

        Validated 1..365 days; invalid values raise ValueError and never
        touch the stored setting. Applies to NEW grants and renewals —
        already-issued grants keep their own expiry (honest, no retroactive
        extension or truncation)."""
        if not isinstance(days, int) or days < 1 or days > 365:
            raise ValueError("access_days must be an integer 1..365")
        self.conn.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            ("auth.access_days", str(days)))
        self.conn.commit()
        return {"ok": True, "access_days": days}

    # status
    def is_access_granted(self, user_id: int, *, now: float | None = None) -> bool:
        now = now if now is not None else time.time()
        # 3.7.5: access also requires being in the allow-list (owner bypass).
        # A revoked / not-allowed user has no grant, even with a valid row.
        if not self.is_allowed(user_id, now=now):
            return False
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
               now: float | None = None, username: str | None = None,
               name: str | None = None) -> dict:
        """Attempt to authenticate. Returns a status dict:
            {ok, status, remaining, expires_at}
          status in: "granted" | "locked" | "invalid" | "not_authorized"

        Check order (3.7.5 §4.1): allow-list (owner bypass) -> lockout ->
        password -> grant. A user not in the allow-list is rejected before the
        password is even compared (knowing the password alone gives no access).
        """
        now = now if now is not None else time.time()
        if not self.is_allowed(user_id, now=now):
            return {"ok": False, "status": "not_authorized", "remaining": 0,
                    "expires_at": None}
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
            # 3.9.0 / FR-10: record the login AND (open access) make sure an
            # allow-list row exists so the owner can see + manage + revoke this
            # user. Never downgrades an existing 'revoked' row on success is
            # impossible here: a revoked user cannot pass verify() at all.
            self._record_login(user_id, now, username=username, name=name)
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

    # -- 3.7.5 allow-list management (owner actions) ------------------------
    def add_user(self, user_id: int, *, username: str | None = None,
                 name: str | None = None, added_by: int | None = None,
                 note: str | None = None) -> dict:
        """Add (or re-allow) a user to the allow-list. Never adds the owner
        (implicit). Re-adding an existing user re-allows it and, deliberately,
        clears any stale grant so the user must re-authenticate fresh."""
        user_id = int(user_id)
        if user_id <= 0:
            return {"ok": False, "error": "invalid id"}
        if self.owner_id is not None and user_id == self.owner_id:
            return {"ok": False, "error": "owner is always allowed"}
        now = time.time()
        self.conn.execute(
            """INSERT INTO allowed_users(user_id, username, name, status, added_by,
                                         added_at, note)
               VALUES (?,?,?,'allowed',?,?,?)
               ON CONFLICT(user_id) DO UPDATE SET
                 status='allowed',
                 username=COALESCE(excluded.username, allowed_users.username),
                 name=COALESCE(excluded.name, allowed_users.name),
                 revoke_reason=NULL""",
            (user_id, username, name, added_by, now, note))
        self._clear_grant(user_id)
        return {"ok": True, "user_id": user_id}

    def set_user_status(self, user_id: int, status: str,
                        *, reason: str | None = None) -> bool:
        """Set a user's allow-list status to 'allowed' or 'revoked'. Both
        transitions clear any active grant: revoke takes effect immediately, and
        re-allow does NOT restore a stale/stolen session (the user must
        re-authenticate)."""
        if status not in ("allowed", "revoked"):
            return False
        self.conn.execute(
            "UPDATE allowed_users SET status=?, revoke_reason=? WHERE user_id=?",
            (status, reason, user_id))
        self._clear_grant(user_id)
        return True

    def revoke_user(self, user_id: int, *, reason: str | None = None) -> bool:
        return self.set_user_status(user_id, "revoked", reason=reason)

    def reallow_user(self, user_id: int) -> bool:
        return self.set_user_status(user_id, "allowed")

    def remove_user(self, user_id: int) -> bool:
        """Remove from the allow-list entirely (also revokes the grant)."""
        self.conn.execute("DELETE FROM allowed_users WHERE user_id=?", (user_id,))
        self._clear_grant(user_id)
        return True

    def _clear_grant(self, user_id: int) -> None:
        self.conn.execute(
            "UPDATE access SET revoked=1, expires_at=NULL WHERE user_id=?",
            (user_id,))
        self.conn.commit()

    def state_of(self, user_id: int, *, now: float | None = None) -> str:
        """Derived state for the UI:
        'owner' | 'allowed' | 'awaiting_first_login' | 'blocked' | 'revoked' | 'not_allowed'.

        With open access (default) a brand-new Telegram id is 'awaiting_first_login'
        (it may enter the shared password), not 'not_allowed'. 'not_allowed' only
        appears in the legacy locked-down mode (open_access=False, no row) and
        'revoked' for an explicit revocation.
        """
        now = now if now is not None else time.time()
        if self.owner_id is not None and user_id == self.owner_id:
            return "owner"
        row = self.conn.execute(
            "SELECT status FROM allowed_users WHERE user_id=?", (user_id,)).fetchone()
        # An explicit revocation is the most significant state: it supersedes a
        # concurrent lockout (an operator action beats a brute-force cooldown).
        if row is not None and row["status"] == "revoked":
            return "revoked"
        if self.lockout_remaining(user_id, now=now) > 0:
            return "blocked"
        if self.is_access_granted(user_id, now=now):
            return "allowed"
        if row is not None and row["status"] == "allowed":
            return "awaiting_first_login"
        # No explicit row: open access -> may try the password; legacy
        # locked-down -> not allowed.
        return "awaiting_first_login" if self.is_allowed(user_id, now=now) else "not_allowed"

    def list_users(self, *, q: str | None = None) -> list[dict]:
        """List allow-list users with their derived state (owner-gated caller).
        ``q`` filters by exact Telegram id or case-insensitive name/username.
        """
        now = time.time()
        rows = self.conn.execute(
            """SELECT a.user_id, a.username, a.name, a.status, a.added_by,
                      a.added_at, a.last_login_at, a.revoke_reason, a.note,
                      g.expires_at AS grant_expires
               FROM allowed_users a
               LEFT JOIN access g ON g.user_id = a.user_id
               ORDER BY (a.last_login_at IS NULL), a.last_login_at DESC, a.user_id"""
        ).fetchall()
        out = []
        for r in rows:
            uid = r["user_id"]
            out.append({
                "user_id": uid,
                "username": r["username"],
                "name": r["name"],
                "status": r["status"],
                "state": self.state_of(uid, now=now),
                "added_by": r["added_by"],
                "added_at": r["added_at"],
                "last_login_at": r["last_login_at"],
                "revoke_reason": r["revoke_reason"],
                "note": r["note"],
                "expires_at": r["grant_expires"],
                "lockout_remaining": self.lockout_remaining(uid, now=now),
            })
        if q and q.strip():
            s = q.strip()
            ql = s.lower()
            out = [u for u in out
                   if (s.isdigit() and int(s) == u["user_id"])
                   or (ql in (u["username"] or "").lower())
                   or (ql in (u["name"] or "").lower())]
        return out

    def _record_login(self, user_id: int, now: float, *,
                      username: str | None = None, name: str | None = None) -> None:
        """Record a successful login for the owner's visibility + management.

        3.9.0 / FR-10 (open access): upsert an ``allowed_users`` row so that a
        brand-new Telegram id that authenticated with the shared password is
        visible to the owner (who can then revoke or note it). An existing
        'revoked' row is never created/overwritten here because a revoked user
        cannot reach a successful verify(); an existing 'allowed' row is only
        refreshed (last_login_at + display fields). The owner (implicit) has no
        row and is left untouched.
        """
        if self.owner_id is not None and user_id == self.owner_id:
            return
        existing = self.conn.execute(
            "SELECT status FROM allowed_users WHERE user_id=?", (user_id,)).fetchone()
        if existing is None:
            self.conn.execute(
                """INSERT INTO allowed_users(user_id, username, name, status,
                                             added_by, added_at, last_login_at)
                   VALUES (?,?,?,'allowed',?,?,?)""",
                (user_id, username, name, self.owner_id, now, now))
        else:
            self.conn.execute(
                """UPDATE allowed_users SET last_login_at=?,
                   username=COALESCE(?, username), name=COALESCE(?, name)
                   WHERE user_id=?""",
                (now, username, name, user_id))

    # -- 3.14.0 / FR-10 §3.1: gate management (owner-controlled) -------------
    def gate_enabled(self, *, now: float | None = None) -> bool:
        """Is the SHARED-PASSWORD gate enabled?

        Default True (the 3.7.x behaviour: a configured password gates access).
        The owner may switch it OFF from the Mini App; the password itself is
        PRESERVED (never deleted) so switching back on is instant and does not
        require re-entering it. Switching the gate off never disables the
        Telegram initData verification, the owner check or the API gate -- it
        only removes the shared-password step for allowed users (they still
        need a valid, signed Telegram identity)."""
        row = self.conn.execute(
            "SELECT value FROM settings WHERE key='auth.gate_enabled'").fetchone()
        if row is None:
            return True
        return row["value"] != "0"

    def set_gate_enabled(self, enabled: bool) -> dict:
        """Enable/disable the shared-password gate (owner action, atomic).

        Disabling is refused when no password exists (nothing to gate -- that
        is the plain open mode). Enabling is refused when no password exists
        too (there would be nothing to authenticate against). Returns
        {ok, error?}."""
        if not self.has_password():
            return {"ok": False,
                    "error": "password not configured — set one first"}
        self.conn.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            ("auth.gate_enabled", "1" if enabled else "0"))
        self.conn.commit()
        return {"ok": True, "gate_enabled": bool(enabled)}

    def grant_without_password(self, user_id: int, *, now: float | None = None,
                               username: str | None = None,
                               name: str | None = None) -> dict:
        """Grant access WITHOUT the shared password (gate disabled mode).

        Identity is still proven by a valid signed initData upstream and the
        allow-list is still enforced (a 'revoked' user never passes), so this
        cannot become a public unauthenticated entry. Mirrors the grant write
        of verify() exactly (same expiry, same login recording)."""
        now = now if now is not None else time.time()
        if not self.is_allowed(user_id, now=now):
            return {"ok": False, "status": "not_authorized", "remaining": 0,
                    "expires_at": None}
        if self.lockout_remaining(user_id, now=now) > 0:
            return {"ok": False, "status": "locked",
                    "remaining": self.lockout_remaining(user_id, now=now),
                    "expires_at": None}
        expires = now + self._grant_days() * 86400
        self.conn.execute(
            """INSERT INTO access(user_id, granted_at, expires_at, revoked)
               VALUES (?,?,?,0)
               ON CONFLICT(user_id) DO UPDATE SET
                 granted_at=excluded.granted_at,
                 expires_at=excluded.expires_at, revoked=0""",
            (user_id, now, expires))
        self._record_login(user_id, now, username=username, name=name)
        self.conn.commit()
        return {"ok": True, "status": "granted", "remaining": 0,
                "expires_at": expires}

    def change_password(self, old_password: str, new_password: str, *,
                        min_length: int = 8) -> dict:
        """Owner-initiated password change.

        Requires the CURRENT password (a stolen Mini App session alone cannot
        swap the password), rejects a new password equal to the old one and
        enforces a minimum length. On success the new hash replaces the old
        one and the lockout counter is cleared by set_password()."""
        stored = self._stored_hash()
        if stored is None:
            return {"ok": False, "error": "password not configured"}
        if not verify_password(old_password or "", stored):
            return {"ok": False, "error": "wrong old password"}
        if not new_password or len(new_password) < min_length:
            return {"ok": False, "error": f"new password too short (min {min_length})"}
        if verify_password(new_password, stored):
            return {"ok": False, "error": "new password must differ from the old one"}
        self.set_password(new_password)
        return {"ok": True}

    def revoke_all_grants(self, keep_user_id: int | None) -> int:
        """Revoke every user grant except `keep_user_id` (the acting owner).

        Returns the number of rows revoked. The owner themselves is implicit
        and never needs a grant, so keeping their row is a no-op safety."""
        cur = self.conn.execute(
            "UPDATE access SET revoked=1 WHERE revoked=0 AND user_id IS NOT ? ",
            (keep_user_id,))
        n = cur.rowcount
        self.conn.commit()
        return n
