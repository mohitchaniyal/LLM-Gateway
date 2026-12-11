"""Fixed-window (per minute) RPM/TPM limits in Redis, checked and
incremented atomically by a Lua script."""

import time
from dataclasses import dataclass

from fastapi import HTTPException, status

from llm_gateway.apps.tenants.services import AuthContext
from llm_gateway.apps.usage.services import spend_key
from llm_gateway.core.redis import get_redis
from llm_gateway.core.telemetry import RATE_LIMITED

RESERVE_LUA = """
local rpm_limit = tonumber(ARGV[1])
local tpm_limit = tonumber(ARGV[2])
local est = tonumber(ARGV[3])
local r = tonumber(redis.call('GET', KEYS[1]) or '0')
local t = tonumber(redis.call('GET', KEYS[2]) or '0')
if rpm_limit > 0 and r + 1 > rpm_limit then return 'rpm' end
if tpm_limit > 0 and t + est > tpm_limit then return 'tpm' end
redis.call('INCR', KEYS[1])
redis.call('EXPIRE', KEYS[1], 120)
redis.call('INCRBY', KEYS[2], est)
redis.call('EXPIRE', KEYS[2], 120)
return 'ok'
"""

_script = None


@dataclass
class Reservation:
    tpm_key: str | None
    estimated_tokens: int


def _too_many(reason: str, ctx: AuthContext) -> HTTPException:
    RATE_LIMITED.labels(tenant=ctx.tenant_name, reason=reason).inc()
    retry_after = 60 - int(time.time()) % 60
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail=f"Rate limit exceeded ({reason.upper()})",
        headers={"Retry-After": str(retry_after)},
    )


async def reserve(ctx: AuthContext, estimated_tokens: int) -> Reservation:
    if not ctx.rpm_limit and not ctx.tpm_limit:
        return Reservation(None, estimated_tokens)

    global _script
    redis = get_redis()
    if _script is None:
        _script = redis.register_script(RESERVE_LUA)

    window = int(time.time()) // 60
    rpm_key = f"rl:{ctx.key_id}:rpm:{window}"
    tpm_key = f"rl:{ctx.key_id}:tpm:{window}"
    result = await _script(
        keys=[rpm_key, tpm_key],
        args=[ctx.rpm_limit or 0, ctx.tpm_limit or 0, estimated_tokens],
    )
    if result != "ok":
        raise _too_many(result, ctx)
    return Reservation(tpm_key, estimated_tokens)


async def reconcile(reservation: Reservation, actual_tokens: int) -> None:
    """Replace the token estimate with the real count."""
    if reservation.tpm_key:
        diff = actual_tokens - reservation.estimated_tokens
        if diff:
            await get_redis().incrby(reservation.tpm_key, diff)


async def check_budget(ctx: AuthContext) -> None:
    if ctx.monthly_budget_usd is None:
        return
    spent = float(await get_redis().get(spend_key(ctx.tenant_id)) or 0)
    if spent >= ctx.monthly_budget_usd:
        RATE_LIMITED.labels(tenant=ctx.tenant_name, reason="budget").inc()
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail="Monthly budget exhausted for this tenant",
        )


async def add_spend(tenant_id: int, cost: float) -> None:
    if cost > 0:
        redis = get_redis()
        key = spend_key(tenant_id)
        await redis.incrbyfloat(key, cost)
        await redis.expire(key, 40 * 86400)
