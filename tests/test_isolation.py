"""Test-isolation regression tests (3.5.9.2).

These PROVE (not assume) that the pytest suite cannot accidentally read/write
the working or production SQLite via DB, backup, or restore paths:

* `backup.create_backup()` shells out to an external script. We prove a test
  can never let that real script run, and that any argv it would receive is
  inert.
* `backup.restore_plan()` writes a safety snapshot next to the live DB. We prove
  that, under the conftest guard, the snapshot lands in a temp dir — never in
  the real project `data/` directory.
* The fixture DB is the only live DB a test sees, and a missing backup file
  fails safely instead of falling back to a production path.

They rely on the autouse `_redirect_production_data_paths` fixture in
conftest.py; none of them open the real `data/data.db`.
"""
from __future__ import annotations

import os
import sqlite3

import pytest

from app.core import backup


# ---------------------------------------------------------------------------
# create_backup(): the external-script path
# ---------------------------------------------------------------------------

def test_create_backup_never_runs_real_script(db, tmp_path):
    """Under the conftest guard, a stray create_backup() call in a test can never
    reach the real external backup script.

    The guard points backup.BACKUP_SCRIPT at a temp path that does not exist,
    so the `is_file()` guard short-circuits with a safe error BEFORE
    subprocess.run is ever reached. We bomb subprocess.run to prove it is not
    invoked, and assert the returned error references the (temp) redirected
    path, not the real production script path.
    """
    import subprocess
    called = []
    orig_run = subprocess.run
    def _bomb(*args, **kwargs):
        called.append(args)
        raise AssertionError("subprocess.run must not be invoked by create_backup in tests")
    # Temporarily reinstall a recording bomb for the duration of this call.
    subprocess.run = _bomb
    try:
        res = backup.create_backup()
    finally:
        subprocess.run = orig_run

    assert res["ok"] is False
    assert "script not found" in res["error"]
    # The path in the error is the guarded temp path, not the real home/bin path.
    assert os.fspath(tmp_path) in res["error"]
    # subprocess.run was NEVER called.
    assert called == []


# ---------------------------------------------------------------------------
# restore_plan(): the safety snapshot must stay in the temp DATA_DIR
# ---------------------------------------------------------------------------

def test_restore_plan_safety_snapshot_stays_in_tmp(db, tmp_path):
    """Under the conftest guard, the safety snapshot is written into the
    redirected (temp) DATA_DIR, never the real project data/ directory."""
    # a valid sqlite backup to validate
    bp = tmp_path / "valid-backup.db"
    s = sqlite3.connect(str(bp)); s.execute("CREATE TABLE t(x)"); s.commit(); s.close()

    plan = backup.restore_plan(db, str(bp))
    assert plan["ok"] is True
    safety = plan["safety_backup"]
    assert safety  # a snapshot was produced

    # It must live under the temp dir (the redirected DATA_DIR), never the real
    # project data/ directory.
    assert os.fspath(tmp_path) in safety
    # The snapshot is a new file that actually exists on disk in the temp dir.
    assert os.path.isfile(safety)
    # And the real project data/ dir must NOT contain a same-named safety file.
    import pathlib
    real_data = pathlib.Path(backup.__file__).resolve().parent.parent / "data"
    assert not (real_data / os.path.basename(safety)).exists()


def test_restore_plan_missing_backup_fails_safely(db, tmp_path):
    """A missing backup file fails fast with a clear error and creates NO safety
    snapshot (no fallback to any other path)."""
    plan = backup.restore_plan(db, str(tmp_path / "definitely-missing.db"))
    assert plan["ok"] is False
    assert plan["error"] == "backup not found"
    assert "safety_backup" not in plan or not plan.get("safety_backup")


# ---------------------------------------------------------------------------
# The fixture DB is the only live DB; no production path is reachable
# ---------------------------------------------------------------------------

def test_fixture_db_is_a_temp_file(db, tmp_path):
    """The `db` fixture's live database is a temp file, never the real data.db."""
    live = backup._live_db_path(db)
    assert os.fspath(tmp_path) in live
    assert live.endswith("test.db")


def test_backup_dirs_are_redirected(db, tmp_path):
    """The conftest guard redirects both DATA_DIR and BACKUP_DIR into tmp_path."""
    assert os.fspath(tmp_path) in str(backup.DATA_DIR)
    assert os.fspath(tmp_path) in str(backup.BACKUP_DIR)
