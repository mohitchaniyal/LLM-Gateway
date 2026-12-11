from typing import Annotated

from fastapi import Depends
from sqlmodel import Session
from sqlmodel.ext.asyncio.session import AsyncSession

from llm_gateway.core.db import (
    get_async_reader_session,
    get_async_session,
    get_session,
)

AsyncSessionDep = Annotated[AsyncSession, Depends(get_async_session)]
AsyncReaderSessionDep = Annotated[
    AsyncSession, Depends(get_async_reader_session)
]
SyncSessionDep = Annotated[Session, Depends(get_session)]
