from datetime import date, datetime, timedelta
from decimal import Decimal

from fastapi import APIRouter, Query
from pydantic import BaseModel
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from llm_gateway.apps.tenants.dependencies import AdminDep, AuthDep
from llm_gateway.apps.usage.models import RequestLog, UsageDaily
from llm_gateway.apps.usage.services import spend_key
from llm_gateway.core.dependencies import AsyncReaderSessionDep
from llm_gateway.core.redis import get_redis

usage_router = APIRouter(
    prefix="/admin", tags=["admin: usage"], dependencies=[AdminDep]
)
tenant_usage_router = APIRouter(prefix="/v1", tags=["tenant self-service"])


class UsageRow(BaseModel):
    day: date
    tenant_id: int
    virtual_key_id: int
    model_name: str
    requests: int
    errors: int
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    cost_usd: Decimal


class RequestLogOut(BaseModel):
    request_id: str
    trace_id: str | None
    virtual_key_id: int
    conversation_id: str | None
    model_name: str
    kind: str
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    cost_usd: Decimal
    latency_ms: int
    status: str
    error: str | None
    created_at: str


class MeOut(BaseModel):
    tenant_id: int
    tenant_name: str
    key_id: int
    key_prefix: str
    allowed_models: list[str] | None
    rpm_limit: int | None
    tpm_limit: int | None
    monthly_budget_usd: float | None
    spent_this_month_usd: float
    expires_at: datetime | None


def _default_start() -> date:
    return date.today() - timedelta(days=30)


async def _usage(
    session: AsyncSession, start: date, end: date, tenant_id: int | None
) -> list[UsageDaily]:
    query = select(UsageDaily).where(
        UsageDaily.day >= start, UsageDaily.day <= end
    )
    if tenant_id is not None:
        query = query.where(UsageDaily.tenant_id == tenant_id)
    result = await session.exec(
        query.order_by(col(UsageDaily.day), col(UsageDaily.model_name))
    )
    return list(result.all())


async def _requests(
    session: AsyncSession, tenant_id: int, limit: int
) -> list[RequestLogOut]:
    result = await session.exec(
        select(RequestLog)
        .where(RequestLog.tenant_id == tenant_id)
        .order_by(col(RequestLog.created_at).desc())
        .limit(limit)
    )
    return [
        RequestLogOut(
            **{
                **r.model_dump(),
                "conversation_id": (
                    str(r.conversation_id) if r.conversation_id else None
                ),
                "created_at": r.created_at.isoformat(),
            }
        )
        for r in result.all()
    ]


# ------------------------------------------------------------------ admin
@usage_router.get("/usage", response_model=list[UsageRow])
async def all_usage(
    session: AsyncReaderSessionDep,
    start: date = Query(default_factory=_default_start),
    end: date = Query(default_factory=date.today),
):
    """Daily usage for every tenant (rollup, refreshed every 5 minutes)."""
    return await _usage(session, start, end, None)


@usage_router.get("/tenants/{tenant_id}/usage", response_model=list[UsageRow])
async def tenant_usage(
    tenant_id: int,
    session: AsyncReaderSessionDep,
    start: date = Query(default_factory=_default_start),
    end: date = Query(default_factory=date.today),
):
    """Daily usage from the rollup table (refreshed every 5 minutes)."""
    return await _usage(session, start, end, tenant_id)


@usage_router.get(
    "/tenants/{tenant_id}/requests", response_model=list[RequestLogOut]
)
async def tenant_requests(
    tenant_id: int,
    session: AsyncReaderSessionDep,
    limit: int = Query(default=50, le=500),
):
    """Most recent raw request logs, for debugging."""
    return await _requests(session, tenant_id, limit)


# ---------------------------------------------------- tenant self-service
@tenant_usage_router.get("/me", response_model=MeOut)
async def me(auth: AuthDep):
    """The calling key's tenant, limits and month-to-date spend."""
    spent = await get_redis().get(spend_key(auth.tenant_id))
    return MeOut(**auth.model_dump(), spent_this_month_usd=float(spent or 0))


@tenant_usage_router.get("/usage", response_model=list[UsageRow])
async def my_usage(
    auth: AuthDep,
    session: AsyncReaderSessionDep,
    start: date = Query(default_factory=_default_start),
    end: date = Query(default_factory=date.today),
):
    """Your tenant's daily usage (refreshed every 5 minutes)."""
    return await _usage(session, start, end, auth.tenant_id)


@tenant_usage_router.get("/requests", response_model=list[RequestLogOut])
async def my_requests(
    auth: AuthDep,
    session: AsyncReaderSessionDep,
    limit: int = Query(default=50, le=200),
):
    """Your tenant's most recent requests."""
    return await _requests(session, auth.tenant_id, limit)
