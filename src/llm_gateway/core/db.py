from collections.abc import AsyncGenerator, Generator
from functools import lru_cache

from sqlalchemy import Engine
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlmodel import Session, create_engine
from sqlmodel.ext.asyncio.session import AsyncSession

from .config import get_settings
from .telemetry import instrument_engine


# Sync engines (Celery workers, Alembic)
@lru_cache
def get_engine() -> Engine:
    engine = create_engine(get_settings().SYNC_DB_WRITER, pool_pre_ping=True)
    instrument_engine(engine)
    return engine


def get_session() -> Generator[Session]:
    with Session(get_engine()) as session:
        yield session


# Async engines (API)
@lru_cache
def get_async_engine() -> AsyncEngine:
    engine = create_async_engine(
        get_settings().ASYNC_DB_WRITER, pool_pre_ping=True
    )
    instrument_engine(engine)
    return engine


@lru_cache
def get_async_reader_engine() -> AsyncEngine:
    engine = create_async_engine(
        get_settings().ASYNC_DB_READER, pool_pre_ping=True
    )
    instrument_engine(engine)
    return engine


def async_session() -> AsyncSession:
    """A writer session for use outside of FastAPI dependencies
    (e.g. inside a streaming response generator)."""
    return AsyncSession(get_async_engine(), expire_on_commit=False)


async def release_connection(session: AsyncSession) -> None:
    """End the session's transaction and give its connection back to the
    pool. Call before slow I/O such as an LLM call: otherwise the request
    holds an idle connection for the whole call, and the pool (15 per
    process) caps concurrent requests at 15. Objects already loaded stay
    readable (detached); the session can still be used, and will check out
    a new connection if it is."""
    await session.close()


async def get_async_session() -> AsyncGenerator[AsyncSession, None]:
    async with async_session() as session:
        yield session


async def get_async_reader_session() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSession(
        get_async_reader_engine(), expire_on_commit=False
    ) as session:
        yield session
