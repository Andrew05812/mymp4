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
    allow_text INTEGER,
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
    allow_text INTEGER,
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

# --- 3.7.0 content-management layer -------------------------------------

POSTS_SQL = """
CREATE TABLE IF NOT EXISTS posts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id     INTEGER NOT NULL,
    account_id    INTEGER,
    origin_chat   INTEGER NOT NULL,
    origin_msg_id INTEGER NOT NULL,
    grouped_id    INTEGER,
    kind          TEXT NOT NULL,
    media_type    TEXT NOT NULL,
    caption       TEXT,
    caption_mode  TEXT NOT NULL DEFAULT 'keep',
    caption_template TEXT,
    frame_path    TEXT,
    frame_source  TEXT NOT NULL DEFAULT 'none',
    ts            REAL NOT NULL,
    deleted_at    REAL,
    UNIQUE(source_id, origin_msg_id)
);
CREATE INDEX IF NOT EXISTS idx_posts_source ON posts(source_id);
CREATE INDEX IF NOT EXISTS idx_posts_grouped ON posts(grouped_id);
CREATE INDEX IF NOT EXISTS idx_posts_ts ON posts(ts DESC);
CREATE INDEX IF NOT EXISTS idx_posts_account ON posts(account_id);
CREATE TABLE IF NOT EXISTS post_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
    pos INTEGER NOT NULL,
    origin_msg_id INTEGER NOT NULL,
    media_type TEXT NOT NULL,
    file_ref TEXT,
    UNIQUE(post_id, origin_msg_id)
);
CREATE INDEX IF NOT EXISTS idx_post_items_post ON post_items(post_id, pos);
"""

ACCESS_SQL = """
CREATE TABLE IF NOT EXISTS access (
    user_id    INTEGER PRIMARY KEY,
    granted_at REAL,
    expires_at REAL,
    revoked    INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS access_attempts (
    user_id      INTEGER PRIMARY KEY,
    fails        INTEGER NOT NULL DEFAULT 0,
    locked_until REAL,
    last_fail_at REAL
);
"""

ACCOUNTS_SQL = """
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT,
    user_id INTEGER UNIQUE,
    session_path TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    created_at REAL NOT NULL,
    last_seen REAL
);
CREATE INDEX IF NOT EXISTS idx_accounts_status ON accounts(status);
"""

# --- 3.7.5 allow-list access control --------------------------------------
# The owner (OWNER_ID) is implicit and always allowed. Every other Telegram
# user must have an explicit row here with status='allowed' to even attempt the
# password gate. `username`/`name` are display-only (a username can change and
# is never used as the identifier; `user_id` is the identity). `status` is
# 'allowed' | 'revoked'; the other states the UI shows (blocked / awaiting first
# login / not allowed) are derived from lockout + grant + row presence.
ALLOWED_USERS_SQL = """
CREATE TABLE IF NOT EXISTS allowed_users (
    user_id       INTEGER PRIMARY KEY,
    username      TEXT,
    name          TEXT,
    status        TEXT NOT NULL DEFAULT 'allowed',
    added_by      INTEGER,
    added_at      REAL,
    last_login_at REAL,
    revoke_reason TEXT,
    note          TEXT
);
CREATE INDEX IF NOT EXISTS idx_allowed_users_status ON allowed_users(status);
"""

# 3.10.0 / FR-08: first-class routing destinations. Additive — a fresh table;
# legacy source/category/global rules are untouched. The policy columns mirror
# RuleConfig (None => inherit the dataclass default). `source_ids` / `category_ids`
# are JSON arrays (empty = no restriction). `chat_id` NULL => default TARGET_CHAT;
# `topic_id` is the forum reply_to within that chat (NULL => no reply).
TOPICS_SQL = """
CREATE TABLE IF NOT EXISTS topics (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL UNIQUE,
    enabled         INTEGER NOT NULL DEFAULT 1,
    chat_id         INTEGER,
    topic_id        INTEGER,
    priority        INTEGER NOT NULL DEFAULT 0,
    source_ids      TEXT NOT NULL DEFAULT '[]',
    category_ids    TEXT NOT NULL DEFAULT '[]',
    allow_video     INTEGER,
    allow_video_note INTEGER,
    allow_animation INTEGER,
    allow_photo     INTEGER,
    allow_document  INTEGER,
    allow_album     INTEGER,
    allow_text      INTEGER,
    min_duration    INTEGER,
    max_duration    INTEGER,
    min_size        INTEGER,
    max_size        INTEGER,
    min_resolution  INTEGER,
    max_resolution  INTEGER,
    include_keywords TEXT,
    exclude_keywords TEXT,
    keyword_mode    TEXT,
    caption_mode    TEXT,
    caption_template TEXT,
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_topics_enabled ON topics(enabled);
"""


# ---------------------------------------------------------------------------
# 3.13.0 — v13 objects (ADDITIVE; applied by the v12 -> v13 migration in
# db.py). The 3.12.0 code ignores all of them, so a rollback to 3.12.0 on a
# v13 schema is safe (or restore the pre-3.13.0 backup).
#
#   posts.caption_explicit (column, added via _ensure_column in db.py):
#       1 = the operator edited the caption explicitly; the auto-send path
#       must use the post's caption as-is (no rule re-rendering).
#       0 (default) = legacy behaviour: rules render the caption.
#
#   source_accounts: which account captured which source channel (FR-11) —
#       per-account source import + the media-resolver's candidate order.
#
#   forwarded: the manual-forward ledger (FR-09.3). One row per
#       (destination, source post, mode); the UNIQUE key makes the duplicate
#       guard a plain primary lookup. dest_topic uses 0 as the "no forum
#       topic" sentinel (Telegram's root topic), so the UNIQUE constraint
#       cannot be defeated by NULL semantics.
# ---------------------------------------------------------------------------
FORWARDED_SQL = """
CREATE TABLE IF NOT EXISTS source_accounts (
    channel_id  INTEGER NOT NULL,
    account_id  INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    first_seen  REAL NOT NULL,
    PRIMARY KEY (channel_id, account_id)
);

CREATE TABLE IF NOT EXISTS forwarded (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    dest_chat        INTEGER NOT NULL,
    dest_topic       INTEGER NOT NULL DEFAULT 0,
    source_id        INTEGER NOT NULL,
    origin_msg_id    INTEGER NOT NULL,
    mode             TEXT NOT NULL,
    delivered_msg_id INTEGER,
    ts               REAL NOT NULL,
    UNIQUE(dest_chat, dest_topic, source_id, origin_msg_id, mode)
);
CREATE INDEX IF NOT EXISTS idx_forwarded_source
    ON forwarded(source_id, origin_msg_id);
"""

DEDUP_SQL = """
CREATE TABLE IF NOT EXISTS media_fingerprints (
    fp           TEXT PRIMARY KEY,
    doc_id       INTEGER,
    size         INTEGER,
    duration     REAL,
    file_name    TEXT,
    mime         TEXT,
    first_dm     INTEGER,
    first_source INTEGER,
    first_ts     REAL,
    hits         INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_mf_first_dm ON media_fingerprints(first_dm);
"""
