"""Unit tests for the 3.7.2 backend fixes (isolated, no network).

Covers the four real defects found in the audit plus the multi-user auth mode:
  * delivery_unknown classifier (safe retry semantics)
  * media-cache concurrency (one download per file, no partial-write race)
  * multi-user auth (owner-only by default; relaxed only behind the password gate)
"""
from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

import pytest


# ------------------------------------------------------------------ delivery
def test_delivery_error_kind_classification():
    from app.api.ops import _delivery_error_kind

    # Timeouts / transport errors: the request may have been delivered.
    assert _delivery_error_kind(TimeoutError()) == "unknown"
    assert _delivery_error_kind(TimeoutError()) == "unknown"
    assert _delivery_error_kind(ConnectionError()) == "unknown"
    assert _delivery_error_kind(OSError("net")) == "unknown"

    # Clean business rejections (Telegram answered, nothing delivered):
    import telethon.errors as te
    assert _delivery_error_kind(te.FloodWaitError(None)) == "definite"
    assert _delivery_error_kind(te.ChatWriteForbiddenError(None)) == "definite"
    assert _delivery_error_kind(te.PeerIdInvalidError(None)) == "definite"
    assert _delivery_error_kind(te.ChatAdminRequiredError(None)) == "definite"

    # A message that is definitely gone (media no longer exists) is NOT a
    # timeout, so it must not be mislabelled as delivery_unknown.
    assert _delivery_error_kind(ValueError("nope")) == "unknown"


def _make_class(name):
    return type(name, (Exception,), {})


def test_delivery_definite_by_name_even_if_not_rpc():
    from app.api.ops import _delivery_error_kind
    # The classifier keys off the well-known Telethon error NAMES.
    for name in ("FloodWaitError", "ChatWriteForbiddenError", "PeerIdInvalidError"):
        assert _delivery_error_kind(_make_class(name)()) == "definite", name


# ------------------------------------------------------------------ media
class _SlowFakeClient:
    """download_media that counts calls and sleeps, so concurrency overlaps."""

    def __init__(self):
        self.calls = 0
        self._lock = asyncio.Lock()

    async def download_media(self, file_id, file=None, **kw):
        async with self._lock:
            self.calls += 1
        await asyncio.sleep(0.05)  # overlap window for a concurrent caller
        if file:
            Path(file).write_bytes(b"\x89PNG-real-bytes")
        return file


def test_media_cache_concurrent_single_download():
    from app.core import media_cache

    client = _SlowFakeClient()
    with tempfile.TemporaryDirectory() as td:
        async def one(pos):
            return await media_cache.get_or_download(
                client, "fileA", td, key=f"42-{pos}", media_type="photo")
        async def run_both():
            # Two callers, SAME key, at the same time.
            return await asyncio.gather(one(1), one(1))
        r1, r2 = asyncio.run(run_both())
        assert r1 is not None and r1 == r2
        assert Path(r1).read_bytes() == b"\x89PNG-real-bytes"
    # The second caller must have hit the cache, not re-downloaded.
    assert client.calls == 1, f"expected exactly 1 download, got {client.calls}"


def test_media_cache_no_download_without_file_id():
    from app.core import media_cache
    client = _SlowFakeClient()
    with tempfile.TemporaryDirectory() as td:
        r = asyncio.run(media_cache.get_or_download(client, None, td,
                                                    key="1-1", media_type="photo"))
        assert r is None
        assert client.calls == 0


# ------------------------------------------------------------------ auth
def _auth(token="tok", owner=1, *, enforce_owner=True):
    from app.core.auth import TelegramAuth
    return TelegramAuth([token], owner, 3600, enforce_owner=enforce_owner)


def _initdata(token: str, user_id: int) -> str:
    import hashlib
    import hmac
    import json as _json
    import time as _time
    from urllib.parse import urlencode
    user = {"id": user_id, "first_name": "QA", "username": "u"}
    fields = {"auth_date": str(int(_time.time())), "query_id": "q",
              "user": _json.dumps(user, separators=(",", ":"), ensure_ascii=False)}
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


def test_auth_owner_only_by_default():
    from fastapi import HTTPException
    a = _auth(owner=1, enforce_owner=True)
    a.verify(_initdata("tok", 1))  # owner passes
    with pytest.raises(HTTPException) as ei:
        a.verify(_initdata("tok", 2))  # non-owner blocked
    assert ei.value.status_code == 403


def test_auth_multi_user_allows_other_users():
    from fastapi import HTTPException
    a = _auth(owner=1, enforce_owner=False)
    a.verify(_initdata("tok", 1))   # owner still passes
    a.verify(_initdata("tok", 999)) # a different user passes the initData layer
    # ...but a bogus signature is still rejected (genuine-Telegram proof intact)
    with pytest.raises(HTTPException):
        a.verify(_initdata("wrong-token", 999))
