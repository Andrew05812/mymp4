"""Tests for the avatar cache and protected avatar endpoint."""
from __future__ import annotations

import pytest

from app.core.avatars import AvatarCache


def test_avatar_cache_path_and_missing(tmp_path) -> None:
    ac = AvatarCache(tmp_path)
    assert ac.path_for(-100123).name == "-100123.jpg"
    assert ac.get(-100123) is None  # no file yet
    assert ac.is_fresh(-100123) is False


def test_avatar_cache_stores_and_reads(tmp_path) -> None:
    ac = AvatarCache(tmp_path)
    ac._write(-100123, b"jpegbytes", "photo_1")
    p = ac.get(-100123)
    assert p is not None and p.read_bytes() == b"jpegbytes"
    assert ac.stored_photo_id(-100123) == "photo_1"
    assert ac.is_fresh(-100123) is True
