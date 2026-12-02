"""Phone numbers arrive transcribed from speech, in whatever format the
caller or the speech-to-text model produced. They're normalised before
validation: spaces, dashes, dots and brackets are removed, a leading + is
kept, and what's left must be 7 to 15 digits."""

import httpx
import pytest
from sqlalchemy import select

from app.database import get_db
from app.main import app
from app.models import Booking, Slot
from app.services.booking_service import InvalidPhoneError, normalize_phone

PHONE_REPROMPT = "Sorry, could you repeat your phone number?"


async def post_booking(session_factory, slot_id, phone):
    async def test_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = test_db
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.post(
                "/tools/book_slot",
                json={"slot_id": slot_id, "caller_name": "Ama", "caller_phone": phone},
            )
    finally:
        app.dependency_overrides.pop(get_db, None)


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
    with pytest.raises(InvalidPhoneError):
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
    response = await post_booking(session_factory, open_slot, raw)

    assert response.status_code == 200, response.text
    async with session_factory() as session:
        booking = await session.scalar(select(Booking).where(Booking.slot_id == open_slot))
    assert booking.caller_phone == expected


@pytest.mark.parametrize(
    "raw",
    [
        "12345",              # too short, even before normalising
        "020 123 456x",       # a letter left after normalising
        "zero two zero one",  # transcribed as words
        "",
    ],
)
async def test_bad_number_asks_the_caller_to_repeat_it(session_factory, open_slot, raw):
    response = await post_booking(session_factory, open_slot, raw)

    # A 422 the agent can act on: it says the reprompt and asks again,
    # instead of telling the caller something went wrong.
    assert response.status_code == 422, response.text
    body = response.json()
    assert body["spoken_reprompt"] == PHONE_REPROMPT
    assert "phone" in body["detail"].lower()

    # Nothing was booked, and the slot is still open for the retry.
    async with session_factory() as session:
        booking = await session.scalar(select(Booking).where(Booking.slot_id == open_slot))
        slot = await session.get(Slot, open_slot)
    assert booking is None
    assert slot.is_booked is False
