"""Tests for password-gated access (3.7.0, security-sensitive).

Covers: hashing (never plaintext), verify, the 10-step lockout sequence with a
hard lock at the end, lockout blocking even a correct password, success granting
a 7-day window that expires, streak reset on success, and — critically — that the
state survives a simulated bot restart (a fresh Access object on the same DB).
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


def test_password_never_plaintext(acc):
    a, _ = acc
    assert PWD not in a._stored_hash()
    assert a._stored_hash()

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

def test_wrong_password_locks_60s(acc):
    a, _ = acc
    r = a.verify(1, "nope", now=1000.0)
    assert r["status"] == "invalid" and r["remaining"] == 60
    assert a.lockout_remaining(1, now=1001.0) == 59

def test_locked_blocks_even_correct_password(acc):
    a, _ = acc
    a.verify(1, "nope", now=1000.0)
    r = a.verify(1, PWD, now=1030.0)  # still within 60s
    assert r["status"] == "locked"

def test_lockout_progression_and_hard_lock(acc):
    a, _ = acc
    user = 42
    t = 100_000.0
    seen = []
    for _ in range(12):
        rem = a.lockout_remaining(user, now=t)
        if rem > 0:
            t += rem + 1
        r = a.verify(user, "nope", now=t)
        seen.append(r["remaining"])
    expected = [60, 300, 600, 3600, 7200, 18000, 36000, 86400, 172800, 604800,
                604800, 604800]
    assert seen == expected  # hard-locks at the last value, never reopens

def test_success_resets_streak(acc):
    a, _ = acc
    a.verify(1, "nope", now=1000.0)   # fails=1
    t = 1000.0 + 60 + 1
    a.verify(1, PWD, now=t)            # success -> streak cleared
    r = a.verify(1, "nope", now=t + 1)  # next failure restarts at 60
    assert r["remaining"] == 60

def test_state_survives_restart(acc):
    a, conn = acc
    a.verify(1, "nope", now=1000.0)    # locks
    # Simulate a restart: a brand-new Access object on the SAME connection.
    a2 = pa.Access(conn)
    assert a2.lockout_remaining(1, now=1001.0) == 59
    assert a2.verify(1, PWD, now=2000.0)["status"] == "granted"

def test_change_password_clears_lockout(acc):
    a, _ = acc
    a.verify(1, "nope", now=1000.0)
    a.set_password("new-pwd")
    assert a.lockout_remaining(1, now=1001.0) == 0
    assert a.verify(1, "new-pwd", now=1002.0)["status"] == "granted"

def test_no_password_configured_fails_closed(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "b.db"))
    Database(conn)
    a = pa.Access(conn)  # never set a password
    r = a.verify(1, "anything", now=1000.0)
    assert r["ok"] is False and r["status"] == "invalid"
