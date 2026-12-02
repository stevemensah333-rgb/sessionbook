"""SessionBook can't double-book a slot.

These tests run against a real PostgreSQL database, never SQLite: SQLite
ignores `SELECT ... FOR UPDATE`, so a race test there would prove nothing.

Start the throwaway test database first:

    docker compose up -d postgres-test

Override the connection with TEST_DATABASE_URL if you need to.
"""

import asyncio
import os
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base, get_db
from app.main import app
from app.models import Booking, Provider, Slot

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+asyncpg://sessionbook_user:localdevpassword@localhost:5433/sessionbook_test",
)

CONCURRENT_CALLERS = 10
SLOT_TAKEN = "That slot was just taken, would you like another time?"


@pytest_asyncio.fixture
async def engine():
    if not TEST_DATABASE_URL.startswith("postgresql"):
        pytest.fail("These tests need PostgreSQL. SQLite ignores SELECT ... FOR UPDATE.")

    # One pooled connection per caller, so every request really holds its own
    # transaction and nobody waits for a free connection instead of the lock.
    engine = create_async_engine(
        TEST_DATABASE_URL, pool_size=CONCURRENT_CALLERS, max_overflow=0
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


async def test_ten_callers_racing_for_one_slot_get_exactly_one_booking(
    session_factory, open_slot
):
    # Every request gets its own database session (and its own pooled
    # connection), then waits here until all ten have arrived. They are released together, so they hit the booking
    # transaction at the same moment instead of one after another.
    start_line = asyncio.Barrier(CONCURRENT_CALLERS)

    async def racing_db():
        async with session_factory() as session:
            await start_line.wait()
            yield session

    app.dependency_overrides[get_db] = racing_db
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            responses = await asyncio.gather(
                *(
                    client.post(
                        "/tools/book_slot",
                        json={
                            "slot_id": open_slot,
                            "caller_name": f"Caller {i}",
                            "caller_phone": f"+23320000000{i}",
                        },
                    )
                    for i in range(CONCURRENT_CALLERS)
                )
            )
    finally:
        app.dependency_overrides.pop(get_db, None)

    winners = [r for r in responses if r.status_code == 200]
    losers = [r for r in responses if r.status_code != 200]

    # Exactly one caller is booked and gets a confirmation code.
    assert len(winners) == 1, [r.status_code for r in responses]
    code = winners[0].json()["confirmation_code"]
    assert len(code) == 6

    # The other nine get the answer the voice agent knows how to say.
    assert len(losers) == CONCURRENT_CALLERS - 1
    for response in losers:
        assert response.status_code == 409
        assert response.json() == {"detail": SLOT_TAKEN}

    # And the database agrees: one booking, the winner's, and the slot is taken.
    async with session_factory() as session:
        bookings = (
            await session.scalars(select(Booking).where(Booking.slot_id == open_slot))
        ).all()
        slot = await session.get(Slot, open_slot)
    assert len(bookings) == 1
    assert bookings[0].confirmation_code == code
    assert slot.is_booked is True


async def test_unique_constraint_rejects_a_second_booking_that_skips_the_lock(
    session_factory, open_slot
):
    # Write straight to the bookings table, with no row lock and no is_booked
    # check, the way a buggy code path might. The UNIQUE constraint on
    # bookings.slot_id is the safety net that has to catch it.
    async with session_factory() as session:
        session.add(
            Booking(
                slot_id=open_slot,
                caller_name="First",
                caller_phone="+233200000001",
                confirmation_code="AAAAAA",
            )
        )
        await session.commit()

    async with session_factory() as session:
        session.add(
            Booking(
                slot_id=open_slot,
                caller_name="Second",
                caller_phone="+233200000002",
                confirmation_code="BBBBBB",
            )
        )
        with pytest.raises(IntegrityError) as rejected:
            await session.commit()

    # Make sure it was the slot_id constraint that fired, not some other one.
    assert "bookings_slot_id_key" in str(rejected.value)

    async with session_factory() as session:
        count = await session.scalar(
            select(func.count()).select_from(Booking).where(Booking.slot_id == open_slot)
        )
    assert count == 1
