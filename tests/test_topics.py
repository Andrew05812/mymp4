"""FR-08 Topics (mymp4 3.10.0) — unit tests.

Covers the Topic model, scope (source/category) filters, routing (match /
dedup / priority / disabled / no-match), preview == send (the SAME evaluate +
apply_caption the send path uses), the v10 migration (idempotent, routing_mode
defaults to legacy), CRUD, and history preservation on delete.
"""
from __future__ import annotations

import sqlite3

import pytest

from app.core import rules
from app.core.db import CURRENT_VERSION, Database
from app.core.topics import (
    Topic, allowed_destinations, preview_caption, preview_types, route_topics,
    topic_matches_scope,
)
from app.core.rules import RuleConfig


@pytest.fixture
def db(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "topics.db"))
    conn.row_factory = sqlite3.Row
    d = Database(conn)
    yield d, conn
    conn.close()


def _video_topic(**kw):
    base = dict(id=1, name="Videos", enabled=True, chat_id=100, topic_id=None,
                priority=5, source_ids=[], category_ids=[],
                policy=RuleConfig(allow_video=True, allow_photo=False,
                                  allow_document=False))
    base.update(kw)
    return Topic(**base)


# -- migration ---------------------------------------------------------------

def test_migrate_to_current_adds_topics_and_default_mode(db):
    d, conn = db
    v = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
    assert v == str(CURRENT_VERSION)  # 3.10.1: v11 (v10 topics + allow_text)
    assert conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='topics'").fetchone()
    # 3.10.1: allow_text column exists on all three policy tables
    for tbl in ("source_settings", "category_settings", "topics"):
        cols = [r[1] for r in conn.execute(f"PRAGMA table_info({tbl})")]
        assert "allow_text" in cols
    assert d.get_routing_mode() == "legacy"  # back-compat: legacy is the default


def test_migration_is_idempotent(db):
    d, conn = db
    Database(conn)  # run the migration again on the already-current DB
    v = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
    assert v == str(CURRENT_VERSION)
    assert d.list_topics() == []


# -- policy conversion / defaults -------------------------------------------

def test_policy_defaults_inherited_from_ruleconfig(db):
    d, _ = db
    tid = d.insert_topic(name="Defaults")
    t = d.get_topic(tid)
    assert t.policy.allow_video is True
    assert t.policy.allow_photo is False
    assert t.policy.allow_album is True
    assert t.policy.caption_mode == "keep"


def test_policy_round_trip(db):
    d, _ = db
    tid = d.insert_topic(name="P", chat_id=7, source_ids=[1, 2], category_ids=[3],
                         priority=9,
                         policy={"allow_video": False, "allow_photo": True,
                                 "min_duration": 30, "include_keywords": "foo,bar",
                                 "caption_mode": "prepend"})
    t = d.get_topic(tid)
    assert t.policy.allow_video is False
    assert t.policy.allow_photo is True
    assert t.policy.min_duration == 30
    assert t.policy.include_keywords == "foo,bar"
    assert t.policy.caption_mode == "prepend"
    assert t.source_ids == [1, 2]
    assert t.category_ids == [3]


# -- scope filters -----------------------------------------------------------

def test_source_filter_excludes_other_sources():
    t = _video_topic(source_ids=[5])
    ok, reason = topic_matches_scope(
        t, source_id=1, category_id=None)
    assert ok is False and reason


def test_empty_scope_matches_everything():
    t = _video_topic(source_ids=[], category_ids=[])
    ok, _ = topic_matches_scope(
        t, source_id=999, category_id=42)
    assert ok is True


# -- routing -----------------------------------------------------------------

def test_route_allows_matching_video():
    t = _video_topic()
    route = route_topics([t], source_id=1, category_id=None,
                         media_type="video", meta={}, text="")
    assert len(route) == 1
    assert route[0]["reason"] is None
    assert allowed_destinations(route)[0]["chat_id"] == 100


def test_route_filters_disallowed_content():
    t = _video_topic()  # photo not allowed
    route = route_topics([t], source_id=1, category_id=None,
                         media_type="photo", meta={}, text="")
    assert len(route) == 1
    assert route[0]["reason"] is not None      # considered but rejected
    assert allowed_destinations(route) == []    # -> the post is filtered


def test_route_dedup_same_destination():
    t1 = _video_topic(id=1, priority=5, name="A")
    t2 = _video_topic(id=2, priority=1, name="B", chat_id=100)  # same (100, None)
    route = route_topics([t1, t2], 1, None, "video", {}, "")
    assert len(route) == 1
    assert route[0]["topic_id"] == 1  # highest priority wins


def test_route_disabled_topic_skipped():
    t = _video_topic(id=1)
    off = _video_topic(id=2, enabled=False, chat_id=999)
    route = route_topics([t, off], 1, None, "video", {}, "")
    assert all(r["topic_id"] != 2 for r in route)


def test_route_no_match_yields_empty():
    t = _video_topic(source_ids=[42])  # scope excludes source 1
    route = route_topics([t], 1, None, "video", {}, "")
    assert route == []
    assert allowed_destinations(route) == []


def test_route_multi_destination_video_plus_photo():
    vid = _video_topic(id=1, chat_id=100)
    pho = _video_topic(id=2, chat_id=200, policy=RuleConfig(allow_photo=True,
                                                            allow_video=False))
    route = route_topics([vid, pho], 1, None, "photo", {}, "")
    dests = allowed_destinations(route)
    assert [d["chat_id"] for d in dests] == [200]  # only the photo topic accepts it


# -- album stays intact (routed as a unit) -----------------------------------

def test_album_routed_as_unit_to_matching_destination():
    t = _video_topic()  # allow_video; a video album's anchor is classified 'video'
    route = route_topics([t], 1, None, media_type="video", meta={}, text="")
    dests = allowed_destinations(route)
    assert len(dests) == 1  # ONE destination for the whole album (not per-item)


# -- preview == send (same evaluate + apply_caption) -------------------------

def test_preview_types_matches_evaluate():
    t = _video_topic()
    pt = preview_types(t, meta={}, text="")
    for mtype in rules.ALL_TYPES:
        assert pt[mtype]["allowed"] == rules.evaluate(t.policy, mtype, {}, "")[0]
        assert pt[mtype]["reason"] == rules.evaluate(t.policy, mtype, {}, "")[1]


def test_preview_caption_equals_send_path_caption():
    t = _video_topic(policy=RuleConfig(allow_video=True, caption_mode="prepend",
                                       caption_template="[#src] {text}"))
    got = preview_caption(t, "orig", source_title="T", source_username="u",
                          category="C", date="01.01.2026", time="00:00")
    expected = rules.apply_caption(
        t.policy, "orig",
        rules.caption_vars(source_title="T", source_username="u", date="01.01.2026",
                           time="00:00", original_caption="orig", category="C",
                           source_link="https://t.me/u"))
    assert got == expected  # byte-for-byte identical to the send path


# -- routing_mode + CRUD + history -------------------------------------------

def test_routing_mode_set_and_validation(db):
    d, _ = db
    d.set_routing_mode("topics")
    assert d.get_routing_mode() == "topics"
    with pytest.raises(ValueError):
        d.set_routing_mode("bogus")


def test_crud_insert_get_update_delete(db):
    d, _ = db
    tid = d.insert_topic(name="V", chat_id=100, priority=3, source_ids=[1, 2],
                         policy={"allow_video": True, "allow_photo": False})
    assert d.get_topic(tid).chat_id == 100
    assert d.update_topic(tid, enabled=False, priority=7) is True
    t = d.get_topic(tid)
    assert t.enabled is False and t.priority == 7
    assert d.delete_topic(tid) is True
    assert d.get_topic(tid) is None


def test_duplicate_name_is_upsert(db):
    d, _ = db
    a = d.insert_topic(name="Dup", chat_id=1)
    b = d.insert_topic(name="Dup", chat_id=2)
    assert a == b  # same row (upsert by name)
    assert len(d.list_topics()) == 1


def test_delete_topic_preserves_history(db):
    d, _ = db
    d.mark_sent(123, 456)
    assert d.is_sent(123, 456) is True
    tid = d.insert_topic(name="X", chat_id=1)
    d.delete_topic(tid)
    assert d.is_sent(123, 456) is True  # delivery history untouched
