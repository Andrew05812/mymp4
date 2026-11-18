"""Telegram Mini App initData validation.

The signature and freshness checks use Telegram's documented scheme and the
Bot token's HMAC-SHA256 secret key. Only the configured owner is authorized.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl

from fastapi import HTTPException


class TelegramAuth:
    def __init__(self, bot_token: str, owner_id: int, max_age_seconds: int = 3600) -> None:
        self.bot_token = bot_token
        self.owner_id = int(owner_id)
        self.max_age_seconds = max_age_seconds

    def _secret_key(self) -> bytes:
        return hmac.new(b"WebAppData", self.bot_token.encode("utf-8"), hashlib.sha256).digest()

    def verify(self, raw_init_data: str) -> None:
        if not raw_init_data:
            raise HTTPException(status_code=401, detail="missing init data")
        try:
            pairs = parse_qsl(raw_init_data, keep_blank_values=True, strict_parsing=True)
            data = dict(pairs)
            received_hash = data.pop("hash", "")
            if not received_hash:
                raise ValueError("missing hash")

            check_string = "\n".join(f"{key}={value}" for key, value in sorted(data.items()))
            calculated = hmac.new(
                self._secret_key(), check_string.encode("utf-8"), hashlib.sha256
            ).hexdigest()
            if not hmac.compare_digest(calculated, received_hash):
                raise HTTPException(status_code=401, detail="bad signature")

            auth_date = int(data.get("auth_date", "0"))
            now = int(time.time())
            if auth_date > now + 30 or now - auth_date > self.max_age_seconds:
                raise HTTPException(status_code=401, detail="expired init data")

            user = json.loads(data["user"])
            if int(user["id"]) != self.owner_id:
                raise HTTPException(status_code=403, detail="not owner")
        except HTTPException:
            raise
        except (ValueError, KeyError, TypeError, json.JSONDecodeError):
            raise HTTPException(status_code=401, detail="invalid init data") from None
