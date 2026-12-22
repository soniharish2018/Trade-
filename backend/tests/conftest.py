import asyncio
import os
import subprocess

import pytest

DSN = os.environ.get("TEST_DATABASE_URL", "postgresql://indexdesk:indexdesk@localhost:5432/indexdesk_test")


def _psql_admin(sql: str) -> None:
    subprocess.run(["su", "postgres", "-c", f'psql -qc "{sql}"'], check=False, capture_output=True)


@pytest.fixture(scope="session")
def database():
    """A fresh database with every migration applied, once per test run."""
    if not os.environ.get("TEST_DATABASE_URL"):
        _psql_admin("DROP DATABASE IF EXISTS indexdesk_test")
        _psql_admin("CREATE DATABASE indexdesk_test OWNER indexdesk")

    async def setup():
        from app.db import connect, migrate

        pool = await connect(DSN)
        await migrate(pool)
        await pool.close()

    asyncio.run(setup())
    return DSN


@pytest.fixture
async def pool(database):
    from app.db import connect

    p = await connect(database)
    await p.execute("TRUNCATE trades, orders, trade_events, alerts, decisions, packets, model_calls RESTART IDENTITY CASCADE")
    yield p
    await p.close()
