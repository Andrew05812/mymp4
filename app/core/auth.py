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
    """Validates Telegram Mini App initData against one or more trusted bot
    tokens. Telegram signs initData with the token of the bot from which the
    Mini App was opened, so supporting several bots requires trying each
    trusted token. The owner allowlist is still enforced.

    ``enforce_owner`` (default True) keeps the historical single-owner model.
    When the deployment opts into multi-user access (``AUTH_MULTI_USER``) the
    initData layer still proves the request is a genuine, fresh Mini App open
    from a trusted bot, but the per-user PASSWORD gate (Access) becomes the
    real authorization for any user — enabling several users to share one
    catalog. It is only relaxed when the password gate is active, so an
    unauthenticated (AUTH_REQUIRED off) deployment stays owner-only.
    """
    def __init__(self, bot_tokens, owner_id: int, max_age_seconds: int = 3600,
                 enforce_owner: bool = True) -> None:
        if isinstance(bot_tokens, str):
            bot_tokens = [bot_tokens]
        self.bot_tokens = [t for t in (bot_tokens or []) if t]
        # Backward-compatible convenience reference to the first trusted token.
        self.bot_token = self.bot_tokens[0] if self.bot_tokens else ""
        self.owner_id = int(owner_id)
        self.max_age_seconds = max_age_seconds
        self.enforce_owner = enforce_owner

    @staticmethod
    def _secret_key(bot_token: str) -> bytes:
        return hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()

    def _is_valid_signature(self, data: dict, received_hash: str, bot_token: str) -> bool:
        check_string = "\n".join(f"{key}={value}" for key, value in sorted(data.items()))
        calculated = hmac.new(
            self._secret_key(bot_token), check_string.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(calculated, received_hash)

    def verify(self, raw_init_data: str) -> None:
        if not raw_init_data:
            raise HTTPException(status_code=401, detail="missing init data")
        try:
            pairs = parse_qsl(raw_init_data, keep_blank_values=True, strict_parsing=True)
            data = dict(pairs)
            received_hash = data.pop("hash", "")
            if not received_hash:
                raise ValueError("missing hash")

            if not self.bot_tokens:
                raise HTTPException(status_code=401, detail="no trusted bot tokens configured")
            matched = any(
                self._is_valid_signature(data, received_hash, tok) for tok in self.bot_tokens
            )
            if not matched:
                raise HTTPException(status_code=401, detail="bad signature")

            auth_date = int(data.get("auth_date", "0"))
            now = int(time.time())
            if auth_date > now + 30 or now - auth_date > self.max_age_seconds:
                raise HTTPException(status_code=401, detail="expired init data")

            user = json.loads(data["user"])
            if self.enforce_owner and int(user["id"]) != self.owner_id:
                raise HTTPException(status_code=403, detail="not owner")
        except HTTPException:
            raise
        except (ValueError, KeyError, TypeError, json.JSONDecodeError):
            raise HTTPException(status_code=401, detail="invalid init data") from None
