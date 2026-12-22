"""PostgreSQL access: one pool, JSON codecs, and a small ordered migration runner."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import asyncpg
import orjson

from .domain import Candle

log = logging.getLogger(__name__)
MIGRATIONS = Path(__file__).resolve().parent.parent / "migrations"


def _enc(v: Any) -> str:
    return orjson.dumps(v, default=str, option=orjson.OPT_SERIALIZE_NUMPY).decode()


async def _init(conn: asyncpg.Connection) -> None:
    for t in ("json", "jsonb"):
        await conn.set_type_codec(t, encoder=_enc, decoder=orjson.loads, schema="pg_catalog")


async def connect(dsn: str, *, min_size: int = 1, max_size: int = 10) -> asyncpg.Pool:
    pool = await asyncpg.create_pool(dsn, min_size=min_size, max_size=max_size, init=_init, command_timeout=30)
    assert pool is not None
    return pool


async def migrate(pool: asyncpg.Pool, directory: Path = MIGRATIONS) -> list[str]:
    """Apply new *.sql files in name order, each in a transaction. Safe to run from several processes."""
    applied: list[str] = []
    files = [(f.name, f.read_text(encoding="utf-8")) for f in sorted(directory.glob("*.sql"))]  # noqa: ASYNC240 (startup)
    async with pool.acquire() as conn:
        await conn.execute("SELECT pg_advisory_lock(727274)")
        try:
            await conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY, applied_at timestamptz DEFAULT now())"
            )
            done = {r["name"] for r in await conn.fetch("SELECT name FROM schema_migrations")}
            for name, sql in files:
                if name in done:
                    continue
                async with conn.transaction():
                    await conn.execute(sql, timeout=300)
                    await conn.execute("INSERT INTO schema_migrations (name) VALUES ($1)", name)
                applied.append(name)
                log.info("migration applied: %s", name)
        finally:
            await conn.execute("SELECT pg_advisory_unlock(727274)")
    return applied


async def upsert_candles(pool: asyncpg.Pool, key: str, tf: str, bars: Iterable[Candle], source: str) -> int:
    """Insert or replace bars. Official provider bars overwrite bars we built from ticks, never the reverse."""
    rows = [(key, tf, b.ts, b.open, b.high, b.low, b.close, float(b.volume or 0), b.oi, source) for b in bars]
    if not rows:
        return 0
    await pool.executemany(
        """INSERT INTO candles (key, tf, ts, open, high, low, close, volume, oi, source)
           VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
           ON CONFLICT (key, tf, ts) DO UPDATE SET open=EXCLUDED.open, high=EXCLUDED.high, low=EXCLUDED.low,
             close=EXCLUDED.close, volume=EXCLUDED.volume, oi=COALESCE(EXCLUDED.oi, candles.oi), source=EXCLUDED.source
           WHERE NOT (EXCLUDED.source = 'ticks' AND candles.source <> 'ticks')""",
        rows,
    )
    return len(rows)


async def fetch_candles(
    pool: asyncpg.Pool, key: str, tf: str, start: datetime, end: datetime | None = None
) -> list[Candle]:
    q = "SELECT ts, open, high, low, close, volume, oi FROM candles WHERE key=$1 AND tf=$2 AND ts>=$3"
    args: list[Any] = [key, tf, start]
    if end is not None:
        q += " AND ts<$4"
        args.append(end)
    rows = await pool.fetch(q + " ORDER BY ts", *args)
    return [Candle(r["ts"], r["open"], r["high"], r["low"], r["close"], r["volume"], r["oi"]) for r in rows]


async def get_setting(pool: asyncpg.Pool, key: str, default: Any = None) -> Any:
    v = await pool.fetchval("SELECT value FROM settings_kv WHERE key=$1", key)
    return default if v is None else v


async def put_setting(pool: asyncpg.Pool, key: str, value: Any) -> None:
    await pool.execute(
        """INSERT INTO settings_kv (key, value) VALUES ($1,$2)
           ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=now()""",
        key,
        value,
    )


async def audit(pool: asyncpg.Pool, actor: str, action: str, detail: dict[str, Any]) -> None:
    await pool.execute("INSERT INTO audit_log (actor, action, detail) VALUES ($1,$2,$3)", actor, action, detail)


def rows_to_dicts(rows: Sequence[asyncpg.Record]) -> list[dict[str, Any]]:
    return [dict(r) for r in rows]
