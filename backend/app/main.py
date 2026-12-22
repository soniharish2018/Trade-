"""Entry point: `uvicorn app.main:app`. One process on purpose; see app/bus.py."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from .api.routes import router
from .bus import Bus
from .config import get_settings
from .db import connect, migrate
from .engine import Engine


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    s = get_settings()
    logging.basicConfig(level=s.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    pool = await connect(s.database_url, max_size=12)
    await migrate(pool)
    bus = Bus()
    e = Engine(s, pool, bus)
    app.state.settings, app.state.engine = s, e
    await e.start()
    try:
        yield
    finally:
        await e.stop()
        await pool.close()


app = FastAPI(title="Index Desk", version="1.0.0", lifespan=lifespan, docs_url=None, redoc_url=None)
app.include_router(router)
