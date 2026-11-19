"""Schema v5 DDL for the reliability layer (events, queue, rules, pause, audit)."""
from __future__ import annotations

EVENTS_SQL = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    etype TEXT NOT NULL,
    source_id INTEGER,
    source_title TEXT,
    tg_msg_id INTEGER,
    media_id TEXT,
    queue_task_id INTEGER,
    dest_chat INTEGER,
    status TEXT,
    error TEXT,
    correlation TEXT,
    detail TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts DESC);
CREATE INDEX IF NOT EXISTS idx_events_type ON events(etype);
CREATE INDEX IF NOT EXISTS idx_events_source ON events(source_id);
CREATE INDEX IF NOT EXISTS idx_events_corr ON events(correlation);
"""

QUEUE_SQL = """
CREATE TABLE IF NOT EXISTS queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id INTEGER NOT NULL,
    tg_msg_id INTEGER NOT NULL,
    grouped_id INTEGER,
    media_type TEXT NOT NULL DEFAULT 'video',
    detected_at REAL NOT NULL,
    enqueued_at REAL NOT NULL,
    started_at REAL,
    completed_at REAL,
    attempts INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    lease_until REAL,
    lease_owner TEXT,
    next_attempt_at REAL,
    last_error TEXT,
    destination INTEGER,
    correlation TEXT,
    idempotency TEXT NOT NULL,
    UNIQUE(source_id, tg_msg_id)
);
CREATE INDEX IF NOT EXISTS idx_queue_status ON queue(status);
CREATE INDEX IF NOT EXISTS idx_queue_pick ON queue(status, next_attempt_at, lease_until);
CREATE INDEX IF NOT EXISTS idx_queue_corr ON queue(correlation);
CREATE INDEX IF NOT EXISTS idx_queue_source ON queue(source_id);
CREATE INDEX IF NOT EXISTS idx_queue_done ON queue(completed_at);
"""

RULES_SQL = """
CREATE TABLE IF NOT EXISTS source_settings (
    source_id INTEGER PRIMARY KEY,
    allow_video INTEGER NOT NULL DEFAULT 1,
    allow_video_note INTEGER NOT NULL DEFAULT 0,
    allow_animation INTEGER NOT NULL DEFAULT 0,
    allow_photo INTEGER NOT NULL DEFAULT 0,
    allow_document INTEGER NOT NULL DEFAULT 0,
    allow_album INTEGER NOT NULL DEFAULT 1,
    min_duration INTEGER, max_duration INTEGER,
    min_size INTEGER, max_size INTEGER,
    min_resolution INTEGER, max_resolution INTEGER,
    include_keywords TEXT, exclude_keywords TEXT,
    keyword_mode TEXT NOT NULL DEFAULT 'any',
    caption_mode TEXT NOT NULL DEFAULT 'keep',
    caption_template TEXT,
    inherit_rules INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS category_settings (
    category_id INTEGER PRIMARY KEY,
    allow_video INTEGER NOT NULL DEFAULT 1,
    allow_video_note INTEGER NOT NULL DEFAULT 0,
    allow_animation INTEGER NOT NULL DEFAULT 0,
    allow_photo INTEGER NOT NULL DEFAULT 0,
    allow_document INTEGER NOT NULL DEFAULT 0,
    allow_album INTEGER NOT NULL DEFAULT 1,
    min_duration INTEGER, max_duration INTEGER,
    min_size INTEGER, max_size INTEGER,
    min_resolution INTEGER, max_resolution INTEGER,
    include_keywords TEXT, exclude_keywords TEXT,
    keyword_mode TEXT NOT NULL DEFAULT 'any',
    caption_mode TEXT NOT NULL DEFAULT 'keep',
    caption_template TEXT,
    inherit_rules INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS source_pause (
    source_id INTEGER PRIMARY KEY,
    paused_at REAL NOT NULL,
    resume_at REAL,
    reason TEXT
);
CREATE TABLE IF NOT EXISTS admin_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    action TEXT NOT NULL,
    target TEXT,
    user_id INTEGER,
    detail TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON admin_audit(ts DESC);
"""
