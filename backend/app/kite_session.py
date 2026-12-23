"""The daily broker session (Zerodha or Upstox). Each login issues a new access token that stops working early the next
morning (Zerodha around 6 AM, Upstox at 3:30 AM), so a person logs in once per trading day from the app. The token is
stored encrypted."""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from datetime import time as dtime
from typing import Any

import asyncpg
from cryptography.fernet import Fernet, InvalidToken

from .domain import IST, utcnow
from .providers.kite import next_expiry_of_token

log = logging.getLogger(__name__)
NAMES = {"kite": "Zerodha", "upstox": "Upstox"}


def next_upstox_expiry(now: datetime) -> datetime:
    """Upstox ends every token at 3:30 AM IST, including one made between midnight and 3:30. Five minutes early."""
    local = now.astimezone(IST)
    cut = datetime.combine(local.date(), dtime(3, 25), IST)
    return cut if local < cut else cut + timedelta(days=1)


class BrokerSession:
    def __init__(self, pool: asyncpg.Pool, secret_key: str, provider: str = "kite"):
        self.pool = pool
        self.provider = provider  # row key in provider_tokens: kite / upstox
        self.name = NAMES[provider]
        self._expiry = next_upstox_expiry if provider == "upstox" else next_expiry_of_token
        self._fernet = Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"kite-session:" + secret_key.encode()).digest()))
        self._hmac_key = hashlib.sha256(b"kite-state:" + secret_key.encode()).digest()
        self._token: str | None = None
        self.expires_at: datetime | None = None
        self.user: str | None = None
        self.listeners: list[Callable[[], None]] = []

    async def load(self) -> None:
        row = await self.pool.fetchrow("SELECT token_enc, expires_at FROM provider_tokens WHERE provider=$1", self.provider)
        if row is None or row["expires_at"] is None or row["expires_at"] <= utcnow():
            return
        try:
            self._token = self._fernet.decrypt(bytes(row["token_enc"])).decode()
            self.expires_at = row["expires_at"]
        except InvalidToken:
            log.warning("stored %s session could not be read (SECRET_KEY changed?); log in again", self.name)

    async def token(self) -> str | None:
        if self._token and self.expires_at and self.expires_at > utcnow():
            return self._token
        return None

    @property
    def connected(self) -> bool:
        return bool(self._token and self.expires_at and self.expires_at > utcnow())

    async def save(self, token: str, user: str | None = None) -> None:
        self._token, self.user = token, user
        self.expires_at = self._expiry(utcnow())
        await self.pool.execute(
            """INSERT INTO provider_tokens (provider, token_enc, expires_at) VALUES ($1, $2, $3)
               ON CONFLICT (provider) DO UPDATE SET token_enc=EXCLUDED.token_enc, expires_at=EXCLUDED.expires_at, updated_at=now()""",
            self.provider,
            self._fernet.encrypt(token.encode()),
            self.expires_at,
        )
        for f in self.listeners:
            f()

    async def clear(self) -> None:
        self._token = self.expires_at = None
        await self.pool.execute("DELETE FROM provider_tokens WHERE provider=$1", self.provider)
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
        return {"connected": self.connected, "expires_at": self.expires_at if self.connected else None, "user": self.user,
                "broker": self.name}


KiteSession = BrokerSession
