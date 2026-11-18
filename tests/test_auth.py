"""Tests for Telegram initData validation and owner authorization."""
from __future__ import annotations

import hashlib
import hmac
import time
from urllib.parse import urlencode

import pytest
from fastapi import HTTPException

from app.core import auth as authmod


def build_init_data(bot_token: str, user_id: int, *, auth_date: int | None = None,
                    extra: dict | None = None, bad_sign: bool = False) -> str:
    """Craft a valid (or tampered) initData string for a given bot token."""
    data = {"user": f'{{"id":{user_id},"first_name":"T"}}', "auth_date": str(auth_date or int(time.time()))}
    if extra:
        data.update(extra)
    secret_key = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    h = hmac.new(secret_key, check.encode(), hashlib.sha256).hexdigest()
    data["hash"] = "0" * 64 if bad_sign else h
    return urlencode(data)


def make_validator(bot_token="TEST:BOT", owner_id=123, extra_tokens=None):
    tokens = [bot_token] + (extra_tokens or [])
    return authmod.TelegramAuth(bot_tokens=tokens, owner_id=owner_id, max_age_seconds=3600)


def test_valid_init_data_passes() -> None:
    v = make_validator()
    v.verify(build_init_data(v.bot_token, v.owner_id))


def test_bad_signature_rejected() -> None:
    v = make_validator()
    with pytest.raises(HTTPException) as e:
        v.verify(build_init_data(v.bot_token, v.owner_id, bad_sign=True))
    assert e.value.status_code == 401


def test_wrong_bot_token_signature_rejected() -> None:
    v = make_validator(bot_token="REAL:BOT")
    with pytest.raises(HTTPException) as e:
        v.verify(build_init_data("OTHER:BOT", v.owner_id))
    assert e.value.status_code == 401


def test_expired_init_data_rejected() -> None:
    v = make_validator()
    old = int(time.time()) - 7200
    with pytest.raises(HTTPException) as e:
        v.verify(build_init_data(v.bot_token, v.owner_id, auth_date=old))
    assert e.value.status_code == 401


def test_foreign_user_rejected() -> None:
    v = make_validator()
    with pytest.raises(HTTPException) as e:
        v.verify(build_init_data(v.bot_token, 999999))
    assert e.value.status_code == 403


def test_missing_init_data_rejected() -> None:
    v = make_validator()
    with pytest.raises(HTTPException):
        v.verify("")


def test_garbage_init_data_rejected() -> None:
    v = make_validator()
    with pytest.raises(HTTPException):
        v.verify("not-a-query-string-at-all")


def test_init_data_from_second_trusted_bot_accepted() -> None:
    # Both bot tokens trusted -> initData signed by either bot is accepted.
    v = make_validator(bot_token="BOT_A", extra_tokens=["BOT_B"], owner_id=123)
    v.verify(build_init_data("BOT_B", 123))
    v.verify(build_init_data("BOT_A", 123))


def test_unknown_bot_signature_rejected() -> None:
    # Only BOT_A trusted; BOT_B signature must be rejected.
    v = make_validator(bot_token="BOT_A", owner_id=123)
    with pytest.raises(HTTPException) as e:
        v.verify(build_init_data("BOT_B", 123))
    assert e.value.status_code == 401


def test_multi_bot_owner_still_enforced() -> None:
    v = make_validator(bot_token="BOT_A", extra_tokens=["BOT_B"], owner_id=123)
    with pytest.raises(HTTPException) as e:
        v.verify(build_init_data("BOT_B", 999999))
    assert e.value.status_code == 403


def test_multi_bot_expired_rejected() -> None:
    v = make_validator(bot_token="BOT_A", extra_tokens=["BOT_B"], owner_id=123)
    old = int(time.time()) - 99999
    with pytest.raises(HTTPException) as e:
        v.verify(build_init_data("BOT_B", 123, auth_date=old))
    assert e.value.status_code == 401


def test_no_trusted_tokens_rejected() -> None:
    v = make_validator(bot_token="", owner_id=123)
    with pytest.raises(HTTPException) as e:
        v.verify(build_init_data("BOT_A", 123))
    assert e.value.status_code == 401
