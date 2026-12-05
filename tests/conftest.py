"""Shared pytest fixtures. Never touches the production data.db.

Isolation invariants (enforced here, see 3.5.9.1 audit):
* The `db` / `raw_conn` fixtures open throwaway SQLite under `tmp_path` and
  pass the open connection explicitly to `Database` — they never reference
  `data/data.db`.
* The module-level production data directory (`config.DATA_DIR`) and the backup
  dir (`app.core.backup.BACKUP_DIR`) are the ONLY code-level references to a
  real on-disk data path. An autouse fixture redirects them to a per-run temp
  dir for the ENTIRE suite, so even a test that calls a `backup.*` helper
  without its own monkeypatch cannot write into the production `data/` dir.
"""
from __future__ import annotations

import sqlite3

import pytest

from app.core import db as dbmod


@pytest.fixture(autouse=True)
def _redirect_production_data_paths(tmp_path, monkeypatch):
    """Fail-safe: point every module-level data/backup path at a temp dir.

    Closes the latent gap where a test that calls a helper defaulting to
    `config.DATA_DIR / data.db` (e.g. `backup.create_backup`) would otherwise
    silently target the production `data/` directory. Redirecting the
    module-level constants is the project's existing idiom (see
    `test_backup._isolate_backup_paths`); here it is applied suite-wide so no
    individual test can forget it.
    """
    data_dir = tmp_path / "prod-data"
    data_dir.mkdir()
    backup_dir = tmp_path / "prod-backups"
    backup_dir.mkdir()

    # config.DATA_DIR (used for data.db / session / safety snapshots)
    import config
    monkeypatch.setattr(config, "DATA_DIR", data_dir)

    # app.core.backup resolves DATA_DIR / BACKUP_DIR from config at import time
    try:
        from app.core import backup
    except Exception:  # pragma: no cover - backup always present in this project
        backup = None
    if backup is not None:
        monkeypatch.setattr(backup, "DATA_DIR", data_dir)
        monkeypatch.setattr(backup, "BACKUP_DIR", backup_dir)
        # create_backup() shells out to this external script. Point it at a
        # (non-existent) temp path so a stray create_backup() call in a test
        # can never reach the real on-disk backup script; the `is_file()` guard
        # then short-circuits with a safe error instead of subprocess.run().
        monkeypatch.setattr(
            backup, "BACKUP_SCRIPT", tmp_path / "backup_tg_video_db.py")

    yield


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
    """A raw connection to inspect the schema without helpers (temp file)."""
    path = tmp_path / "schema.db"
    conn = sqlite3.connect(str(path), check_same_thread=False, timeout=5)
    try:
        yield conn
    finally:
        conn.close()
