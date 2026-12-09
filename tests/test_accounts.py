"""Tests for multi-account management (3.7.0).

The primary account is a normal row (no special case). Adding accounts, the
unified source listing filtered by account, disable/enable, and removal with an
explicit reassignment (history is never deleted; the primary account is
protected) are all covered.
"""
from __future__ import annotations

import sqlite3

import pytest

from app.core.accounts import AccountStore, DEFAULT_ACCOUNT_ID
from app.core.db import Database


@pytest.fixture
def store(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "ac.db"))
    Database(conn)
    conn.execute("INSERT INTO categories(name, topic_id, min_seconds) VALUES ('C', 1, 0)")
    conn.commit()
    s = AccountStore(conn)

    def add_source(channel_id, account_id=None):
        conn.execute("INSERT INTO sources(channel_id, category_id) VALUES (?, 1)", (channel_id,))
        if account_id is not None:
            conn.execute("UPDATE sources SET account_id=? WHERE channel_id=?", (account_id, channel_id))
        conn.commit()

    s._add_source = add_source  # test helper
    yield s, conn
    conn.close()


def test_primary_account_auto_created(store):
    s, _ = store
    accounts = s.list()
    assert any(a["id"] == DEFAULT_ACCOUNT_ID for a in accounts)


def test_primary_is_flagged_and_others_are_not(store):
    """FR-11 regression: is_primary must be authoritative -- id=1 is 1, every
    other account is 0. The UI relies on this to show "основной" and to hide the
    delete button on the primary. (Previously is_primary was never set, so the
    primary was never flagged.)"""
    s, _ = store
    by_id = {a["id"]: a for a in s.list()}
    assert by_id[DEFAULT_ACCOUNT_ID]["is_primary"] == 1
    # add two more accounts -> they must NOT be primary, and the primary stays primary
    a2 = s.add(username="@reader2")
    a3 = s.add(username="@reader3")
    by_id = {a["id"]: a for a in s.list()}
    assert by_id[DEFAULT_ACCOUNT_ID]["is_primary"] == 1
    assert by_id[a2]["is_primary"] == 0
    assert by_id[a3]["is_primary"] == 0
    # only ONE primary, ever
    primaries = [a for a in s.list() if a["is_primary"]]
    assert len(primaries) == 1 and primaries[0]["id"] == DEFAULT_ACCOUNT_ID


def test_ensure_primary_heals_legacy_unflagged_row(store):
    """A DB whose primary row was created before the is_primary column existed
    (is_primary=0) must be healed to is_primary=1 on (re)initialisation."""
    s, conn = store
    # simulate a legacy DB: primary exists but is unflagged
    conn.execute("UPDATE accounts SET is_primary=0 WHERE id=?", (DEFAULT_ACCOUNT_ID,))
    conn.commit()
    AccountStore(conn)  # re-init heals the flag
    assert s.list()[0] and {a["id"]: a["is_primary"] for a in s.list()}[DEFAULT_ACCOUNT_ID] == 1
    assert s.get(DEFAULT_ACCOUNT_ID)["username"] == "@ad4mp4"


def test_add_and_filter_sources(store):
    s, conn = store
    a1 = s.add(username="@a")
    a2 = s.add(username="@b")
    s._add_source(1001, a1)
    s._add_source(2001, a2)
    s._add_source(3001, None)  # primary
    assert [x["channel_id"] for x in s.sources_for_account(a1)] == [1001]
    assert [x["channel_id"] for x in s.sources_for_account(a2)] == [2001]
    assert [x["channel_id"] for x in s.sources_for_account(DEFAULT_ACCOUNT_ID)] == [3001]
    # source_count reflected in list()
    by_id = {a["id"]: a["source_count"] for a in s.list()}
    assert by_id[a1] == 1 and by_id[a2] == 1 and by_id[DEFAULT_ACCOUNT_ID] == 1


def test_disable_and_enable(store):
    s, _ = store
    a1 = s.add(username="@a")
    assert s.disable(a1) is True
    assert s.get(a1)["status"] == "disabled"
    assert s.enable(a1) is True
    assert s.get(a1)["status"] == "active"
    # list(include_disabled=False) hides it while disabled
    s.disable(a1)
    ids = [a["id"] for a in s.list(include_disabled=False)]
    assert a1 not in ids


def test_remove_reassigns_sources(store):
    s, conn = store
    a2 = s.add(username="@b")
    s._add_source(2001, a2)
    r = s.remove(a2)
    assert r["ok"] is True and r["reassigned_sources"] == 1
    # the source now belongs to the primary account
    row = conn.execute("SELECT account_id FROM sources WHERE channel_id=2001").fetchone()
    assert row[0] == DEFAULT_ACCOUNT_ID
    assert s.get(a2) is None


def test_primary_cannot_be_removed(store):
    s, _ = store
    r = s.remove(DEFAULT_ACCOUNT_ID)
    assert r["ok"] is False
    assert s.get(DEFAULT_ACCOUNT_ID) is not None


def test_bad_status_rejected(store):
    s, _ = store
    a1 = s.add(username="@a")
    with pytest.raises(ValueError):
        s.set_status(a1, "bogus")
