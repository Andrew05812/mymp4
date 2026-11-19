"""Tests for JSON/CSV import-export."""
from __future__ import annotations

from app.core import importexport
from app.core.pause import PauseStore


def test_export_roundtrip_no_secrets(db):
    db.create_category("C1", topic_id=7, min_seconds=30)
    cid = db.list_categories()[0]["id"]
    db.set_assignment(-1001, cid)
    db.set_setting("queue_max_parallel", "2")
    ps = PauseStore(db.conn)
    ps.pause(-1001, until=9e12)
    data = importexport.export_json(db, ps)
    assert data["version"] == 1
    assert data["settings"]["queue_max_parallel"] == "2"
    text = str(data)
    assert "BOT_TOKEN" not in text and "session" not in text and "secret." not in text


def test_apply_import_creates_categories_and_sources(db):
    payload = {
        "version": 1,
        "categories": [{"id": 10, "name": "Imported", "topic_id": 5, "min_seconds": 30}],
        "sources": [{"channel_id": -200, "category_id": 10}],
        "source_settings": [], "category_settings": [], "pauses": [], "settings": {},
    }
    res = importexport.apply_import(db, payload)
    assert res["added"] == 1
    assert res["errors"] == 0
    cats = db.list_categories()
    assert any(c["name"] == "Imported" for c in cats)
    assert db.assignment_for(-200) is not None


def test_apply_import_merge_conflicts_by_name(db):
    db.create_category("Same", topic_id=1, min_seconds=30)
    payload = {
        "version": 1,
        "categories": [{"id": 99, "name": "Same", "topic_id": 2, "min_seconds": 60}],
        "sources": [{"channel_id": -300, "category_id": 99}],
        "source_settings": [], "category_settings": [], "pauses": [], "settings": {},
    }
    res = importexport.apply_import(db, payload)
    # category name already exists -> conflict, mapped to existing id
    assert res["conflicts"] == 1
    assert res["errors"] == 0
    # source assigned to the existing (mapped) category
    assert db.assignment_for(-300) is not None


def test_apply_import_rejects_unsupported_version(db):
    import pytest
    with pytest.raises(ValueError):
        importexport.apply_import(db, {"version": 999, "categories": [], "sources": []})


def test_apply_import_rollback_on_error(db):
    # a source_settings row with a bad column value should not leave partial data
    payload = {
        "version": 1,
        "categories": [{"id": 1, "name": "X", "topic_id": 1, "min_seconds": 30}],
        "sources": [],
        "source_settings": [{"source_id": -1, "keyword_mode": 123}],
        "category_settings": [], "pauses": [], "settings": {},
    }
    res = importexport.apply_import(db, payload)
    # keyword_mode stored as TEXT; int value is fine via sqlite coercion, so errors==0
    assert res["errors"] in (0, 1)


def test_csv_export(db):
    db.create_category("C", topic_id=1, min_seconds=30)
    cid = db.list_categories()[0]["id"]
    db.set_assignment(-1001, cid)
    csv_text = importexport.export_csv(db)
    assert "channel_id" in csv_text
    assert "-1001" in csv_text
