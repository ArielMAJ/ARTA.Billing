from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from src.config.env import Config
from src.exceptions.errors import Unavailable

engine = create_async_engine(Config.DATABASE_URL, **Config.ENGINE_ARGS)
_sessions = async_sessionmaker(engine, expire_on_commit=False)


@asynccontextmanager
async def session() -> AsyncIterator[AsyncSession]:
    """All of it is saved at the end, or nothing is."""
    async with _sessions() as db, db.begin():
        yield db


async def wait_turn(db: AsyncSession, *names: str) -> None:
    """One change at a time of the same thing. It ends with the transaction."""
    try:
        await db.execute(text("SET LOCAL lock_timeout = '15s'"))
        await db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))"),
            {"name": ":".join(names)},
        )
    except DBAPIError as error:
        raise Unavailable() from error
