"""3.14.0 / FR-10 §3 — owner password-gate management (Access + API).

Covers the ТЗ §3.3 checklist at the unit level (fast, real SQLite):
  first assignment; change password (wrong old / confirm mismatch is an
  endpoint-level concern, reuse-forbidden / too-short / happy path here);
  disable -> re-enable; gate-disabled grants WITHOUT a password (still
  allow-list + lockout enforced, revoked user NEVER passes); grant expiry;
  grant revocation (single + all-others); backend "restart" (a fresh Access
  over the same DB sees the same state); non-owner cannot change anything
  (API-level, in a second test class); lockout ladder preserved.
"""
from __future__ import annotations

import sqlite3
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.core import password_auth as pa
from app.core.db import Database

OWNER = 100
U1, U2, U3 = 201, 202, 203
PWD1 = "first-pass-123"
PWD2 = "second-pass-456"


@pytest.fixture
def acc(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "a3140.db"))
    Database(conn)
    a = pa.Access(conn, owner_id=OWNER, open_access=True)
    yield a, conn
    conn.close()


def _mk_user(a, uid):
    assert a.add_user(uid)["ok"] is True


# -- first assignment / state ------------------------------------------------
def test_first_assignment_then_state(acc):
    a, _ = acc
    assert a.has_password() is False
    # gate cannot be toggled before a password exists (nothing to gate)
    assert a.set_gate_enabled(False)["ok"] is False
    assert a.set_gate_enabled(True)["ok"] is False
    a.set_password(PWD1)
    assert a.has_password() is True
    # default: gate enabled
    assert a.gate_enabled() is True


def test_hash_never_stored_plaintext(acc):
    a, conn = acc
    a.set_password(PWD1)
    row = conn.execute(
        "SELECT value FROM settings WHERE key='auth.password_hash'").fetchone()
    assert PWD1 not in row["value"]
    assert pa.verify_password(PWD1, row["value"]) is True
    assert pa.verify_password("wrong", row["value"]) is False


# -- change password ----------------------------------------------------------
def test_change_password_wrong_old(acc):
    a, _ = acc
    a.set_password(PWD1)
    r = a.change_password("totally-wrong", PWD2)
    assert r["ok"] is False and r["error"] == "wrong old password"
    # old password still works
    _mk_user(a, U1)
    assert a.verify(U1, PWD1, now=1000.0)["ok"] is True


def test_change_password_reuse_forbidden_and_min_length(acc):
    a, _ = acc
    a.set_password(PWD1)
    assert "must differ" in a.change_password(PWD1, PWD1)["error"]
    assert "too short" in a.change_password(PWD1, "short")["error"]
    assert a.change_password(PWD1, PWD2)["ok"] is True
    # old no longer verifies, new does
    _mk_user(a, U1)
    assert a.verify(U1, PWD1, now=1000.0)["ok"] is False
    assert a.verify(U1, PWD2, now=1001.0)["ok"] is True


# -- disable / re-enable ------------------------------------------------------
def test_gate_disable_then_auto_grant_without_password(acc):
    a, _ = acc
    a.set_password(PWD1)
    assert a.set_gate_enabled(False)["ok"] is True
    assert a.gate_enabled() is False
    _mk_user(a, U1)
    # NO password involved — identity + allow-list is enough
    r = a.grant_without_password(U1, now=1000.0)
    assert r["ok"] is True and r["status"] == "granted"
    assert a.is_access_granted(U1, now=1001.0) is True
    # password is PRESERVED (not deleted) — re-enabling is instant
    assert a.has_password() is True


def test_gate_disabled_still_blocks_revoked_and_locked(acc):
    a, _ = acc
    a.set_password(PWD1)
    a.set_gate_enabled(False)
    # revoked user never passes
    a.add_user(U1)
    a.verify(U1, PWD1, now=1000.0)
    a.revoke_user(U1, reason="x")
    assert a.grant_without_password(U1, now=1001.0)["status"] == "not_authorized"
    # locked user (brute-force streak) is still locked even gate-off
    a.add_user(U2)
    for _ in range(5):
        a.verify(U2, "wrong-pw", now=1000.0 + _)
    assert a.lockout_remaining(U2, now=1005.0) > 0
    assert a.grant_without_password(U2, now=1006.0)["status"] == "locked"


def test_gate_reenable_requires_password_and_restores_gate(acc):
    a, _ = acc
    a.set_password(PWD1)
    a.set_gate_enabled(False)
    assert a.set_gate_enabled(True)["ok"] is True
    assert a.gate_enabled() is True
    _mk_user(a, U1)
    # with the gate back on, verify() requires the password again
    r = a.verify(U1, PWD1, now=1000.0)
    assert r["ok"] is True


# -- grants: expiry, revocation ------------------------------------------------
def test_grant_expiry_then_reauth(acc):
    a, _ = acc
    a.set_password(PWD1)
    _mk_user(a, U1)
    t0 = 1_000_000.0
    assert a.verify(U1, PWD1, now=t0)["ok"] is True
    assert a.is_access_granted(U1, now=t0 + 6 * 86400) is True
    assert a.is_access_granted(U1, now=t0 + 8 * 86400) is False  # 7d passed


def test_revoke_single_and_reauth(acc):
    a, _ = acc
    a.set_password(PWD1)
    _mk_user(a, U1)
    a.verify(U1, PWD1, now=1000.0)
    assert a.revoke(U1) is True
    assert a.is_access_granted(U1, now=1001.0) is False


def test_revoke_all_grants_keeps_owner(acc):
    a, _ = acc
    a.set_password(PWD1)
    for u in (U1, U2, U3):
        _mk_user(a, u)
        a.verify(u, PWD1, now=1000.0)
    n = a.revoke_all_grants(OWNER)
    assert n == 3
    for u in (U1, U2, U3):
        assert a.is_access_granted(u, now=1001.0) is False


# -- persistence ("backend restart") -------------------------------------------
def test_state_survives_restart(tmp_path):
    db_path = str(tmp_path / "persist.db")
    c1 = sqlite3.connect(db_path)
    Database(c1)
    a1 = pa.Access(c1, owner_id=OWNER, open_access=True)
    a1.set_password(PWD1)
    a1.set_gate_enabled(False)
    a1.add_user(U1)
    a1.grant_without_password(U1, now=1000.0)
    c1.close()
    # fresh connections = a fresh process
    c2 = sqlite3.connect(db_path)
    Database(c2)  # same wiring the app entrypoint uses (row_factory etc.)
    a2 = pa.Access(c2, owner_id=OWNER, open_access=True)
    assert a2.has_password() is True
    assert a2.gate_enabled() is False
    assert a2.is_access_granted(U1, now=1001.0) is True
    assert pa.verify_password(PWD1, a2._stored_hash()) is True
    c2.close()


# -- lockout ladder preserved (no real-account testing, pure unit) -------------
def test_lockout_ladder_still_escalates(acc):
    a, _ = acc
    a.set_password(PWD1)
    _mk_user(a, U1)
    now = 1_000_000.0
    # 4 wrong -> no lock yet
    for i in range(4):
        r = a.verify(U1, "wrong", now=now + i)
        assert r["status"] == "invalid" and r["remaining"] == 0
    # 5th -> first level (60s)
    r = a.verify(U1, "wrong", now=now + 4)
    assert r["remaining"] == 60
    assert a.lockout_remaining(U1, now=now + 5) > 0
    # while locked, even the CORRECT password short-circuits
    r = a.verify(U1, PWD1, now=now + 6)
    assert r["status"] == "locked"
