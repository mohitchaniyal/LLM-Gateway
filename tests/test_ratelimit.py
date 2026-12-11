"""RPM/TPM limits (Redis Lua script), TPM reconciliation, budgets and the
conversation lock, against fakeredis."""

import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from llm_gateway.apps.conversations import services as conv_services
from llm_gateway.apps.inference import ratelimit
from llm_gateway.apps.tenants.services import AuthContext
from llm_gateway.apps.usage.services import spend_key


def ctx(**overrides) -> AuthContext:
    base = dict(
        key_id=1,
        key_prefix="vk-abcde",
        tenant_id=10,
        tenant_name="acme",
        allowed_models=None,
        rpm_limit=None,
        tpm_limit=None,
        monthly_budget_usd=None,
        expires_at=None,
    )
    return AuthContext(**{**base, **overrides})


@pytest.fixture
def clock(monkeypatch):
    """Controllable time for the per-minute window."""
    now = {"t": 6000.0}  # start of a minute
    monkeypatch.setattr(
        ratelimit, "time", SimpleNamespace(time=lambda: now["t"])
    )
    return now


async def test_no_limits_skips_redis(redis):
    res = await ratelimit.reserve(ctx(), 100)
    assert res.tpm_key is None
    assert await redis.keys("*") == []


async def test_rpm_limit(redis, clock):
    c = ctx(rpm_limit=3)
    for _ in range(3):
        await ratelimit.reserve(c, 10)
    with pytest.raises(HTTPException) as exc:
        await ratelimit.reserve(c, 10)
    assert exc.value.status_code == 429
    assert "RPM" in exc.value.detail
    assert exc.value.headers["Retry-After"] == "60"


async def test_rpm_window_resets_next_minute(redis, clock):
    c = ctx(rpm_limit=1)
    await ratelimit.reserve(c, 10)
    with pytest.raises(HTTPException):
        await ratelimit.reserve(c, 10)
    clock["t"] += 60
    await ratelimit.reserve(c, 10)  # new window


async def test_retry_after_counts_down_to_next_window(redis, clock):
    c = ctx(rpm_limit=1)
    await ratelimit.reserve(c, 1)
    clock["t"] += 45
    with pytest.raises(HTTPException) as exc:
        await ratelimit.reserve(c, 1)
    assert exc.value.headers["Retry-After"] == "15"


async def test_tpm_limit(redis, clock):
    c = ctx(tpm_limit=1000)
    await ratelimit.reserve(c, 600)
    with pytest.raises(HTTPException) as exc:
        await ratelimit.reserve(c, 600)
    assert "TPM" in exc.value.detail


async def test_rejected_request_does_not_consume_quota(redis, clock):
    c = ctx(rpm_limit=10, tpm_limit=1000)
    await ratelimit.reserve(c, 900)
    with pytest.raises(HTTPException):
        await ratelimit.reserve(c, 200)
    window = int(clock["t"]) // 60
    assert await redis.get(f"rl:1:rpm:{window}") == "1"
    assert await redis.get(f"rl:1:tpm:{window}") == "900"


async def test_reconcile_replaces_estimate_with_actual(redis, clock):
    c = ctx(tpm_limit=1000)
    res = await ratelimit.reserve(c, 800)
    await ratelimit.reconcile(res, 150)
    assert await redis.get(res.tpm_key) == "150"
    # freed tokens are usable again in the same window
    await ratelimit.reserve(c, 800)


async def test_rate_limit_keys_expire(redis, clock):
    res = await ratelimit.reserve(ctx(rpm_limit=5, tpm_limit=500), 10)
    assert 0 < await redis.ttl(res.tpm_key) <= 120


# ------------------------------------------------------------------ budget
async def test_budget_unlimited(redis):
    await ratelimit.check_budget(ctx(monthly_budget_usd=None))


async def test_budget_blocks_when_spent(redis):
    c = ctx(monthly_budget_usd=5.0)
    await ratelimit.check_budget(c)
    await ratelimit.add_spend(c.tenant_id, 4.0)
    await ratelimit.check_budget(c)
    await ratelimit.add_spend(c.tenant_id, 1.5)
    with pytest.raises(HTTPException) as exc:
        await ratelimit.check_budget(c)
    assert exc.value.status_code == 402


async def test_add_spend_accumulates_with_ttl(redis):
    await ratelimit.add_spend(10, 0.25)
    await ratelimit.add_spend(10, 0.5)
    await ratelimit.add_spend(10, 0)  # no-op
    key = spend_key(10)
    assert float(await redis.get(key)) == pytest.approx(0.75)
    assert await redis.ttl(key) > 30 * 86400


# ------------------------------------------------------- conversation lock
async def test_conversation_lock_is_exclusive(redis):
    cid = uuid.uuid4()
    await conv_services.acquire_lock(cid, "req-1")
    with pytest.raises(HTTPException) as exc:
        await conv_services.acquire_lock(cid, "req-2")
    assert exc.value.status_code == 409

    await conv_services.release_lock(cid, "req-1")
    await conv_services.acquire_lock(cid, "req-2")


async def test_lock_release_only_by_owner(redis):
    cid = uuid.uuid4()
    await conv_services.acquire_lock(cid, "owner")
    await conv_services.release_lock(cid, "someone-else")
    assert await redis.get(conv_services.lock_name(cid)) == "owner"


async def test_lock_has_ttl(redis):
    cid = uuid.uuid4()
    await conv_services.acquire_lock(cid, "x")
    assert 0 < await redis.ttl(conv_services.lock_name(cid)) <= 120
