# SessionBook

A FastAPI backend for booking appointments, wired to an AI voice agent (AssemblyAI) so callers can check availability and book a session over a real phone call.

Built as a personal project to learn backend engineering patterns relevant to AI-integrated systems: async APIs, transaction-safe booking logic, and designing REST responses for an AI agent to consume rather than a UI.

## What it actually does

A caller talks to an AI voice agent. The agent doesn't know anything about scheduling itself, it calls this backend's REST endpoints as "tools" whenever it needs real data: today's date, open slots, or to book and confirm a session. The backend owns all the actual logic and data; the agent is a thin conversational layer on top of it.

## Architecture

```
Caller (phone) → AssemblyAI Voice Agent → FastAPI backend → PostgreSQL
```

The voice agent never touches the database directly. It only knows how to call a public HTTPS URL and read back JSON. The FastAPI service is fully independent and testable on its own with plain HTTP requests, no AI involved.

## Tech stack

- **Python 3.13**, **FastAPI**, **Uvicorn**
- **SQLAlchemy 2.0** (async) + **Alembic** for migrations
- **PostgreSQL** (via Docker locally)
- **Pydantic** / **pydantic-settings** for validation and config
- **AssemblyAI Voice Agent API** (HTTP tools mode)

## Project structure

```
sessionbook/
├── app/
│   ├── main.py                 # FastAPI app entrypoint
│   ├── config.py                # env-based settings
│   ├── database.py              # async engine + session
│   ├── models.py                 # SQLAlchemy ORM models
│   ├── schemas.py                # Pydantic request/response models
│   ├── services/
│   │   └── booking_service.py    # booking logic, incl. concurrency handling
│   └── routers/
│       └── tools.py               # endpoints the voice agent calls
├── scripts/
│   ├── seed.py                    # loads sample provider + slots
│   └── create_agent.py             # publishes agent.json to AssemblyAI
├── agent.json                      # voice agent configuration
├── alembic/                        # database migrations
├── docker-compose.yml               # local Postgres
└── requirements.txt
```

## Key design decisions

- **Every timestamp is stored timezone-aware, in UTC** (`DateTime(timezone=True)`), and only converted to the provider's local time at the point of formatting a spoken response. This avoids ambiguity about what a stored time actually means once deployed somewhere with a different server timezone.
- **Double-booking is prevented two ways at once**: a `SELECT ... FOR UPDATE` row lock during the booking transaction, backed by a database-level `UNIQUE` constraint on `bookings.slot_id` as an independent safety net.
- **API responses are written to be spoken, not just parsed.** Each relevant response includes a natural-language field (e.g. `spoken_label`, `spoken_confirmation`) alongside raw data, since the consumer of this API is a voice agent reading text aloud, not a UI rendering it.
- **Input validation stays loose on fields transcribed from speech** (like phone numbers), rather than strict pattern matching, since a strict schema rejection is invisible to the agent and can wrongly tell a caller the system is broken instead of just re-asking a question.

## Running it locally

```bash
# 1. Environment
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # then fill in your real ASSEMBLYAI_API_KEY

# 2. Database (migrations own the schema; the app won't start until you've run them)
docker compose up -d --wait postgres
alembic upgrade head
python -m scripts.seed

# 3. Run the API
uvicorn app.main:app --reload
```

Test it directly, no AI involved:

```bash
curl http://localhost:8000/health
curl -X POST http://localhost:8000/tools/check_availability \
  -H "Content-Type: application/json" -d '{"date": "2026-09-25"}'
```

## Tests

The tests run against a real PostgreSQL database, never SQLite: SQLite
ignores `SELECT ... FOR UPDATE`, so a race test there would prove nothing.
`docker-compose.yml` has a throwaway `postgres-test` service on port 5433
for this; it lives in memory and starts empty every time.

```bash
docker compose up -d --wait postgres-test
venv/bin/pytest -v
```

Set `TEST_DATABASE_URL` to use a different database.

What they prove:

- **`tests/test_concurrent_booking.py`: a slot can't be double-booked.**
  Ten callers try to book the same slot at the same moment through
  `/tools/book_slot`, each with its own database session and connection.
  Exactly one gets a confirmation code, the other nine get the
  `409 "That slot was just taken, would you like another time?"` the voice
  agent knows how to say, and the database holds exactly one booking.
  A second test skips the lock and writes a duplicate booking straight to
  the table; the `UNIQUE` constraint on `bookings.slot_id` rejects it.
- **`tests/test_phone_normalization.py`: phone numbers are normalised.**
  Spaces, dashes, dots and brackets are stripped and a leading `+` is kept,
  so `+233 (20) 123-4567` is stored as `+233201234567`. Anything that
  isn't 7 to 15 digits afterwards gets a `422` with a `spoken_reprompt`
  ("Sorry, could you repeat your phone number?") so the agent asks again,
  and the slot stays open.
- **`tests/test_startup.py`: migrations own the schema.** Starting the app
  against an empty database creates no tables and fails, instead of quietly
  building a schema Alembic doesn't know about.

The race test pauses each request for 50 ms between reading the slot and
writing the booking, so the requests really overlap. Checked by breaking the
code on purpose: with the row lock and the `UNIQUE` constraint both removed,
it fails every time (7 to 10 bookings for one slot); with either one alone,
it passes.

To check the migrations build the schema on an empty database (recreating
the container empties it):

```bash
docker compose up -d --wait --force-recreate postgres-test
venv/bin/alembic -x url=postgresql+psycopg2://sessionbook_user:localdevpassword@localhost:5433/sessionbook_test upgrade head
```

## Wiring up the voice agent

```bash
# Expose the local server publicly
ngrok http 8000
# copy the https://... URL into .env as PUBLIC_API_BASE_URL

# Publish the agent config to AssemblyAI
python -m scripts.create_agent
```

## How to communicate with the agent

The local API, ngrok, and the AssemblyAI voice agent are separate pieces:

1. Keep the FastAPI server running in terminal 1:

   ```bash
   source venv/bin/activate
   venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
   ```

2. Keep ngrok running in terminal 2:

   ```bash
   ngrok http 8000
   ```

   Copy the exact `https://...ngrok-free.app` URL into `.env` as
   `PUBLIC_API_BASE_URL`.

3. Publish the agent from the project root in terminal 3:

   ```bash
   source venv/bin/activate
   venv/bin/python -m scripts.create_agent
   ```

   Save the printed `agent_id`; it is also written to `agent_id.txt`.

4. Open the AssemblyAI Voice Agent playground in your AssemblyAI dashboard,
   choose the published agent, and start a browser conversation. Speak
   naturally: ask for a date, choose one of the available times, then provide
   your name and phone number. The agent calls the booking endpoints through
   ngrok and reads the confirmation code back to you.

The browser or phone does **not** connect directly to the ngrok URL. It
connects to AssemblyAI using the published `agent_id`; AssemblyAI then calls
the ngrok URLs configured in `voice_agent/agent.json`.

To update the published prompt or tools later:

```bash
venv/bin/python -m scripts.create_agent --update YOUR_AGENT_ID
```

For a phone conversation, bind the same `agent_id` to a Twilio number through
AssemblyAI's telephony/SIP integration. Keep Uvicorn and ngrok running during
testing. For production, replace ngrok with a stable HTTPS deployment.

## Environment variables

See `.env.example`. Requires `DATABASE_URL` (async, `postgresql+asyncpg://...`), `ASSEMBLYAI_API_KEY`, and `PUBLIC_API_BASE_URL` (your public tunnel URL).

## Possible extensions

- `/tools/cancel_booking` and `/tools/reschedule` endpoints
- SMS/email confirmation on booking
- API-key protection on the tool endpoints
