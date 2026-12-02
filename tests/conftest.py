"""Shared fixtures: a real PostgreSQL test database.

Start it with `docker compose up -d --wait postgres-test`.
Override the connection with TEST_DATABASE_URL if you need to.
"""

import os
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models import Provider, Slot

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+asyncpg://sessionbook_user:localdevpassword@localhost:5433/sessionbook_test",
)

POOL_SIZE = 10


@pytest_asyncio.fixture
async def engine():
    if not TEST_DATABASE_URL.startswith("postgresql"):
        pytest.fail("These tests need PostgreSQL. SQLite ignores SELECT ... FOR UPDATE.")

    # One pooled connection per caller, so every request really holds its own
    # transaction and nobody waits for a free connection instead of the lock.
    engine = create_async_engine(
        TEST_DATABASE_URL, pool_size=POOL_SIZE, max_overflow=0
    )
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)
    except OSError as exc:
        await engine.dispose()
        pytest.fail(
            f"Can't reach the test database at {TEST_DATABASE_URL} ({exc}). "
            "Run `docker compose up -d postgres-test` first."
        )

    yield engine

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest_asyncio.fixture
async def session_factory(engine):
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest_asyncio.fixture
async def open_slot(session_factory) -> int:
    """One provider with one open slot. Returns the slot id."""
    async with session_factory() as session:
        provider = Provider(name="Test Provider")
        session.add(provider)
        await session.flush()
        start = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(days=1)
        slot = Slot(
            provider_id=provider.id,
            start_time=start,
            end_time=start + timedelta(minutes=30),
            is_booked=False,
        )
        session.add(slot)
        await session.commit()
        return slot.id
