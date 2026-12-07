"""Tests for password-gated access (3.7.1, security-sensitive).

The lockout model (per the 3.7.1 spec):
  - A lockout is applied only after every 5 *consecutive* wrong attempts.
  - Each such 5-strike boundary escalates to the next of 10 levels:
    1 min, 5 min, 10 min, 1 h, 2 h, 5 h, 10 h, 24 h, 2 d, 7 d.
  - At/over the last level the user stays at 7 days until a successful login
    or an operator reset clears the counter.
  - A successful login resets the streak (and therefore lowers the level).
  - The state lives in SQLite, so it survives a bot restart and cannot be
    bypassed by reopening / a new session / restart.

Also covers: hashing (never plaintext), the 7-day grant window, expiry, and
fail-closed when no password is configured.
"""
from __future__ import annotations

import sqlite3

import pytest

from app.core import password_auth as pa
from app.core.db import Database

PWD = "s3cret-PASS"


@pytest.fixture
def acc(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "a.db"))
    Database(conn)
    a = pa.Access(conn)
    a.set_password(PWD)
    yield a, conn
    conn.close()


# ---- hashing / grant ------------------------------------------------------
def test_password_never_plaintext(acc):
    a, _ = acc
    assert PWD not in a._stored_hash()
    assert a._stored_hash()


def test_unicode_and_whitespace_password_roundtrip(acc):
    # §4.2: Cyrillic + mixed + special chars + spaces round-trip EXACTLY. The
    # frontend passes the raw value (no trim); the backend hashes the exact
    # string, so leading/trailing whitespace is significant (no normalization).
    a, _ = acc
    pwd = "Пароль «с кириллицей» !@# $ %^&*   "
    a.set_password(pwd)
    assert a.verify(1, pwd, now=1000.0)["status"] == "granted"
    # a trimmed / altered variant must NOT be accepted
    assert a.verify(1, pwd.rstrip(), now=1000.0)["status"] != "granted"
    assert a.verify(1, pwd[: len(pwd) - 1], now=1000.0)["status"] != "granted"
    # still hashed, never stored in plaintext
    assert pwd not in a._stored_hash()


def test_verify_correct_grants_7_days(acc):
    a, _ = acc
    r = a.verify(1, PWD, now=1000.0)
    assert r["ok"] and r["status"] == "granted"
    assert r["expires_at"] - 1000.0 == 7 * 86400
    assert a.is_access_granted(1, now=1001.0)


def test_access_expires_after_7_days(acc):
    a, _ = acc
    a.verify(1, PWD, now=1000.0)
    assert not a.is_access_granted(1, now=1000.0 + 7 * 86400 + 1)


# ---- the 5-strike escalation ---------------------------------------------
def _try_wrong(a, user, t):
    """Attempt a wrong password at time t, advancing t past any active lock
    first. Returns (result, new_t)."""
    rem = a.lockout_remaining(user, now=t)
    if rem > 0:
        t += rem + 1
    r = a.verify(user, "nope", now=t)
    return r, t


def test_no_lock_before_five_attempts(acc):
    a, _ = acc
    t = 100_000.0
    for _ in range(4):
        r, t = _try_wrong(a, 7, t)
        assert r["status"] == "invalid"
        assert r["remaining"] == 0  # streak < 5 -> no lock yet


def test_lock_applied_on_fifth_attempt(acc):
    a, _ = acc
    t = 100_000.0
    for _ in range(5):
        r, t = _try_wrong(a, 7, t)
    assert r["remaining"] == 60  # first level = 1 minute


def test_full_progression_across_all_ten_levels(acc):
    """One lock per 5 attempts, escalating through all 10 levels to a stable
    7-day hard lock at the end (never reopens)."""
    a, _ = acc
    user = 42
    t = 100_000.0
    seen = []
    for _ in range(pa.MAX_LEVEL * pa.ATTEMPTS_PER_LEVEL + 10):
        r, t = _try_wrong(a, user, t)
        seen.append(r["remaining"])
    # 5 attempts per level -> the lock value appears on every 5th attempt:
    expected = []
    for i in range(pa.MAX_LEVEL * pa.ATTEMPTS_PER_LEVEL + 10):
        n = i + 1  # 1-based failure count
        lvl = pa.lock_level_for(n)
        if lvl <= 0:
            expected.append(0)
        elif lvl >= pa.MAX_LEVEL:
            expected.append(pa.LOCKOUT_SEQUENCE[-1])
        else:
            expected.append(pa.LOCKOUT_SEQUENCE[lvl - 1] if n % 5 == 0 else 0)
    assert seen == expected
    # sanity: the sequence actually hits every level and ends at 7 days
    assert pa.LOCKOUT_SEQUENCE[0] in seen and pa.LOCKOUT_SEQUENCE[-1] in seen
    assert seen[-1] == pa.LOCKOUT_SEQUENCE[-1]  # stays at 7 days


def test_locked_blocks_even_correct_password(acc):
    a, _ = acc
    t = 100_000.0
    for _ in range(5):
        _r, t = _try_wrong(a, 1, t)  # -> 1-minute lock
    r = a.verify(1, PWD, now=t + 10)  # still locked, even with correct pwd
    assert r["status"] == "locked"


def test_success_resets_streak(acc):
    a, _ = acc
    t = 100_000.0
    for _ in range(4):
        _r, t = _try_wrong(a, 1, t)      # streak = 4, no lock
    a.verify(1, PWD, now=t)               # success -> streak cleared
    r, _t2 = _try_wrong(a, 1, t + 1)      # next failure restarts at 0
    assert r["remaining"] == 0
    assert pa.lock_level_for(a.conn.execute(
        "SELECT fails FROM access_attempts WHERE user_id=1").fetchone()["fails"]) == 0


def test_success_after_max_lock_resets(acc):
    """Reaching the 7-day level then logging in correctly lowers the level."""
    a, _ = acc
    user = 9
    t = 100_000.0
    for _ in range(pa.MAX_LEVEL * pa.ATTEMPTS_PER_LEVEL):
        _r, t = _try_wrong(a, user, t)    # now at the 7-day level
    # advance past the 7-day lock, then log in correctly -> streak cleared
    t += pa.LOCKOUT_SEQUENCE[-1] + 1
    r = a.verify(user, PWD, now=t)
    assert r["status"] == "granted"
    fails = a.conn.execute(
        "SELECT fails FROM access_attempts WHERE user_id=?", (user,)).fetchone()
    assert fails is None  # streak fully cleared


# ---- persistence / reset --------------------------------------------------
def test_state_survives_restart(acc):
    a, conn = acc
    t = 100_000.0
    for _ in range(5):
        _r, t = _try_wrong(a, 1, t)       # -> 1-minute lock
    # Simulate a restart: a brand-new Access object on the SAME connection.
    a2 = pa.Access(conn)
    assert a2.lockout_remaining(1, now=t + 1) == 59
    a2.verify(1, "nope", now=t + 30)       # still locked
    assert a2.lockout_remaining(1, now=t + 1) == 59


def test_change_password_clears_lockout(acc):
    a, _ = acc
    t = 100_000.0
    for _ in range(5):
        _r, t = _try_wrong(a, 1, t)        # -> locked
    a.set_password("new-pwd")
    assert a.lockout_remaining(1, now=t + 1) == 0
    assert a.verify(1, "new-pwd", now=t + 2)["status"] == "granted"


def test_no_password_configured_fails_closed(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "b.db"))
    Database(conn)
    a = pa.Access(conn)  # never set a password
    r = a.verify(1, "anything", now=1000.0)
    assert r["ok"] is False and r["status"] == "invalid"


def test_lock_level_helper():
    assert pa.lock_level_for(0) == 0
    assert pa.lock_level_for(4) == 0
    assert pa.lock_level_for(5) == 1
    assert pa.lock_level_for(9) == 1
    assert pa.lock_level_for(10) == 2
    assert pa.lock_level_for(50) == 10
    assert pa.lock_level_for(51) == 10  # capped
    assert pa.lock_level_for(1000) == 10
