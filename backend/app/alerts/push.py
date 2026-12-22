"""Alerts: stored, sent to open apps over the live socket, and pushed through Firebase Cloud Messaging.

Firebase is optional. Without a service-account file, alerts still appear in the app while it is open.
"""

from __future__ import annotations

import base64
import logging
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

import asyncpg
import httpx
import orjson
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

from ..bus import Bus
from ..domain import utcnow

log = logging.getLogger(__name__)

KINDS = {
    "APPROVAL": "A trade is waiting for your approval",
    "TRADE": "Entries, fills and stop-loss orders",
    "EXIT": "Targets, stops and exits",
    "RISK": "Loss limits and order problems",
    "LOGIN": "Zerodha login reminders",
    "NEWS": "Major market news",
    "LEVEL": "Index near a major level, breakouts and breakdowns",
    "SYSTEM": "Data feed, model and server problems",
}
ALWAYS = {"APPROVAL", "RISK"}  # cannot be switched off


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


class FCM:
    def __init__(self, credentials_file: str, base_url: str, token_url: str):
        info = orjson.loads(Path(credentials_file).read_bytes())
        self.project = info["project_id"]
        self.email = info["client_email"]
        self.key = serialization.load_pem_private_key(info["private_key"].encode(), password=None)
        self.base_url, self.token_url = base_url, token_url
        self.http = httpx.AsyncClient(timeout=10.0)
        self._token: str | None = None
        self._exp = 0.0

    async def _access(self) -> str:
        if self._token and time.time() < self._exp - 60:
            return self._token
        now = int(time.time())
        head = _b64(orjson.dumps({"alg": "RS256", "typ": "JWT"}))
        claims = _b64(orjson.dumps({"iss": self.email, "scope": "https://www.googleapis.com/auth/firebase.messaging",
                                    "aud": self.token_url, "iat": now, "exp": now + 3600}))
        sig = self.key.sign(f"{head}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256())  # type: ignore[union-attr,call-arg]
        r = await self.http.post(self.token_url, data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                                                      "assertion": f"{head}.{claims}.{_b64(sig)}"})
        r.raise_for_status()
        d = r.json()
        self._token, self._exp = d["access_token"], time.time() + int(d.get("expires_in", 3600))
        return self._token

    async def send(self, device: str, title: str, body: str, data: dict[str, str], channel: str) -> bool:
        """False when the device token is no longer valid."""
        msg = {"message": {"token": device, "notification": {"title": title, "body": body}, "data": data,
                           "android": {"priority": "high", "notification": {"channel_id": channel}}}}
        r = await self.http.post(f"{self.base_url}/v1/projects/{self.project}/messages:send", json=msg,
                                 headers={"Authorization": f"Bearer {await self._access()}"})
        if (r.status_code in (404, 400) and "UNREGISTERED" in r.text) or ("INVALID_ARGUMENT" in r.text and "token" in r.text):
            return False
        r.raise_for_status()
        return True


class Alerts:
    def __init__(self, pool: asyncpg.Pool, bus: Bus, fcm: FCM | None):
        self.pool, self.bus, self.fcm = pool, bus, fcm
        self.enabled: dict[str, bool] = dict.fromkeys(KINDS, True)

    async def send(self, kind: str, title: str, body: str, *, index: str | None = None, data: dict[str, Any] | None = None,
                   dedupe: str | None = None, within: timedelta = timedelta(hours=6)) -> bool:
        key = dedupe or f"{kind}:{title}"
        recent = await self.pool.fetchval("SELECT 1 FROM alerts WHERE dedupe_key=$1 AND ts > $2", key, utcnow() - within)
        if recent:
            return False
        data = data or {}
        row = await self.pool.fetchrow(
            "INSERT INTO alerts (kind, index_code, title, body, dedupe_key, data, ts) VALUES ($1,$2,$3,$4,$5,$6,$7) RETURNING id, ts",
            kind, index, title, body, key, data, utcnow(),
        )
        alert = {"id": row["id"], "ts": row["ts"], "kind": kind, "index": index, "title": title, "body": body, "data": data}
        await self.bus.publish("alert", alert)
        if self.fcm and (kind in ALWAYS or self.enabled.get(kind, True)):
            pushed = False
            payload = {"kind": kind, "alert_id": str(row["id"])} | {k: str(v) for k, v in data.items() if isinstance(v, (str, int, float))}
            for (device,) in await self.pool.fetch("SELECT token FROM devices"):
                try:
                    ok = await self.fcm.send(device, title, body, payload, kind.lower())
                    pushed = pushed or ok
                    if not ok:
                        await self.pool.execute("DELETE FROM devices WHERE token=$1", device)
                except (httpx.HTTPError, KeyError, ValueError) as e:
                    log.warning("push failed: %s", e)
            if pushed:
                await self.pool.execute("UPDATE alerts SET pushed=true WHERE id=$1", row["id"])
        return True
