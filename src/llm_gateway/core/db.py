from collections.abc import AsyncGenerator, Generator
from functools import lru_cache

from sqlalchemy import Engine
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    # AsyncSession,
    create_async_engine,
)
from sqlmodel import Session, create_engine
from sqlmodel.ext.asyncio.session import AsyncSession

from .config import get_settings


@lru_cache
def get_engine() -> Engine:
    return create_engine(get_settings().SYNC_DB_READER)


def get_session() -> Generator[Session]:
    with Session(get_engine()) as session:
        yield session


@lru_cache
def get_async_engine() -> AsyncEngine:
    return create_async_engine(
        get_settings().ASYNC_DB_READER,
        pool_pre_ping=True,
    )


async def get_async_session() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSession(get_async_engine()) as session:
        yield session
