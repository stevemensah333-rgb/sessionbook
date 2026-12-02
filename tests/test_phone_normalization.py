"""Phone numbers arrive transcribed from speech, in whatever format the
caller or the speech-to-text model produced. They're normalised before
validation: spaces, dashes, dots and brackets are removed, a leading + is
kept, and what's left must be 7 to 15 digits."""

import httpx
import pytest
from sqlalchemy import select

from app.database import get_db
from app.main import app
from app.models import Booking
from app.services.booking_service import normalize_phone


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0201234567", "0201234567"),
        ("+233201234567", "+233201234567"),
        ("+233 20 123 4567", "+233201234567"),
        ("020-123-4567", "0201234567"),
        ("020.123.4567", "0201234567"),
        ("(020) 123 4567", "0201234567"),
        ("+233 (20) 123-4567", "+233201234567"),
        ("+1 (555) 123.4567", "+15551234567"),
        ("  +233 20 123 4567  ", "+233201234567"),
        ("+233\t20\n1234567", "+233201234567"),
    ],
)
def test_formatted_numbers_are_normalised(raw, expected):
    assert normalize_phone(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "123456",            # 6 digits: too short
        "1234567890123456",  # 16 digits: too long
        "+",                 # nothing but a plus
        "233+201234567",     # + not at the start
        "++233201234567",    # two pluses
        "020 123 456x",      # a letter
        "020/123/4567",      # separator that isn't on the list
        "٠٢٠١٢٣٤٥٦٧",        # non-ASCII digits (str.isdigit accepts these)
        "020123456²",        # superscript digit
        "",
    ],
)
def test_invalid_numbers_are_rejected(raw):
    with pytest.raises(ValueError):
        normalize_phone(raw)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("+233 (20) 123-4567", "+233201234567"),
        # Longer than the stored column once formatted; must not be
        # rejected by the request schema before it's normalised.
        ("+233 (0) 20 - 123 - 4567", "+2330201234567"),
    ],
)
async def test_booking_stores_the_normalised_number(
    session_factory, open_slot, raw, expected
):
    async def test_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = test_db
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(
                "/tools/book_slot",
                json={
                    "slot_id": open_slot,
                    "caller_name": "Ama",
                    "caller_phone": raw,
                },
            )
    finally:
        app.dependency_overrides.pop(get_db, None)

    assert response.status_code == 200, response.text
    async with session_factory() as session:
        booking = await session.scalar(select(Booking).where(Booking.slot_id == open_slot))
    assert booking.caller_phone == expected
