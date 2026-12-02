"""Migrations own the schema: starting the app must not create tables."""

from sqlalchemy import inspect as sa_inspect, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app import main
from app.database import Base


async def table_names(engine):
    async with engine.connect() as conn:
        return await conn.run_sync(lambda sync: sa_inspect(sync).get_table_names())


async def test_startup_on_an_unmigrated_database_creates_no_tables(engine, monkeypatch):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.execute(text("DROP TABLE IF EXISTS alembic_version"))
    assert await table_names(engine) == []

    monkeypatch.setattr(main, "engine", engine)
    monkeypatch.setattr(main, "AsyncSessionLocal", async_sessionmaker(engine))

    started = False
    try:
        async with main.lifespan(main.app):
            started = True
    except Exception:
        pass  # expected: slots doesn't exist until `alembic upgrade head`

    assert await table_names(engine) == []
    assert not started, "startup should fail loudly on an unmigrated database"
