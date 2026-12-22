"""The daily Zerodha session. Kite issues a new access token at each login and it stops working early the next
morning, so a person logs in once per trading day from the app. The token is stored encrypted."""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

import asyncpg
from cryptography.fernet import Fernet, InvalidToken

from .domain import utcnow
from .providers.kite import next_expiry_of_token

log = logging.getLogger(__name__)


class KiteSession:
    def __init__(self, pool: asyncpg.Pool, secret_key: str):
        self.pool = pool
        self._fernet = Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"kite-session:" + secret_key.encode()).digest()))
        self._hmac_key = hashlib.sha256(b"kite-state:" + secret_key.encode()).digest()
        self._token: str | None = None
        self.expires_at: datetime | None = None
        self.user: str | None = None
        self.listeners: list[Callable[[], None]] = []

    async def load(self) -> None:
        row = await self.pool.fetchrow("SELECT token_enc, expires_at FROM provider_tokens WHERE provider='kite'")
        if row is None or row["expires_at"] is None or row["expires_at"] <= utcnow():
            return
        try:
            self._token = self._fernet.decrypt(bytes(row["token_enc"])).decode()
            self.expires_at = row["expires_at"]
        except InvalidToken:
            log.warning("stored Kite session could not be read (SECRET_KEY changed?); log in again")

    async def token(self) -> str | None:
        if self._token and self.expires_at and self.expires_at > utcnow():
            return self._token
        return None

    @property
    def connected(self) -> bool:
        return bool(self._token and self.expires_at and self.expires_at > utcnow())

    async def save(self, token: str, user: str | None = None) -> None:
        self._token, self.user = token, user
        self.expires_at = next_expiry_of_token(utcnow())
        await self.pool.execute(
            """INSERT INTO provider_tokens (provider, token_enc, expires_at) VALUES ('kite', $1, $2)
               ON CONFLICT (provider) DO UPDATE SET token_enc=EXCLUDED.token_enc, expires_at=EXCLUDED.expires_at, updated_at=now()""",
            self._fernet.encrypt(token.encode()),
            self.expires_at,
        )
        for f in self.listeners:
            f()

    async def clear(self) -> None:
        self._token = self.expires_at = None
        await self.pool.execute("DELETE FROM provider_tokens WHERE provider='kite'")
        for f in self.listeners:
            f()

    # The login round trip carries a signed state, so a stray callback cannot install someone else's session.
    def new_state(self) -> str:
        nonce = f"{int(time.time())}.{secrets.token_hex(8)}"
        sig = hmac.new(self._hmac_key, nonce.encode(), hashlib.sha256).hexdigest()[:24]
        return f"{nonce}.{sig}"

    def check_state(self, state: str, max_age_s: int = 900) -> bool:
        try:
            ts, nonce, sig = state.split(".")
        except ValueError:
            return False
        good = hmac.new(self._hmac_key, f"{ts}.{nonce}".encode(), hashlib.sha256).hexdigest()[:24]
        return hmac.compare_digest(good, sig) and 0 <= time.time() - int(ts) <= max_age_s

    def status(self) -> dict[str, Any]:
        return {"connected": self.connected, "expires_at": self.expires_at if self.connected else None, "user": self.user}
