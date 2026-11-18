"""Shared pytest fixtures. Never touches the production data.db."""
from __future__ import annotations

import sqlite3

import pytest

from app.core import db as dbmod


@pytest.fixture
def db(tmp_path):
    """Open a brand-new, empty sqlite database in a temp dir and run migrations."""
    path = tmp_path / "test.db"
    conn = sqlite3.connect(str(path), check_same_thread=False, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        yield dbmod.Database(conn)
    finally:
        conn.close()


@pytest.fixture
def raw_conn(tmp_path):
    """A raw sqlite connection to inspect the schema without helpers."""
    path = tmp_path / "schema.db"
    conn = sqlite3.connect(str(path), check_same_thread=False, timeout=5)
    try:
        yield conn
    finally:
        conn.close()
