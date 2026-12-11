"""Unit-test fixtures. No Docker needed:
- Redis    -> fakeredis (with Lua, for the rate-limit script)
- Postgres -> in-memory SQLite (aiosqlite)
- Celery   -> publish calls are captured instead of sent to RabbitMQ
- LLMs     -> the built-in `mock` vendor, or httpx.MockTransport
"""

import os

from cryptography.fernet import Fernet

# Settings are read at import time, so set them before importing the app.
os.environ.update(
    {
        "API_KEY_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "ADMIN_API_KEY": "test-admin-key",
        "SYNC_DB_WRITER": "sqlite://",
        "SYNC_DB_READER": "sqlite://",
        "ASYNC_DB_WRITER": "sqlite+aiosqlite://",
        "ASYNC_DB_READER": "sqlite+aiosqlite://",
        "REDIS_URL": "redis://unused:6379/0",
        "CELERY_BROKER_URL": "memory://",
        "OTEL_ENABLED": "false",
        "LOG_LEVEL": "WARNING",
    }
)

from decimal import Decimal  # noqa: E402

import fakeredis  # noqa: E402
import httpx  # noqa: E402
import pytest  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402
from sqlmodel import SQLModel  # noqa: E402
from sqlmodel.ext.asyncio.session import AsyncSession  # noqa: E402

import llm_gateway.apps.conversations.models  # noqa: E402, F401
import llm_gateway.apps.usage.models  # noqa: E402, F401
from llm_gateway.apps.config.models import (  # noqa: E402
    Vendor,
    VendorModel,
    VendorTier,
)
from llm_gateway.apps.tenants.models import Tenant, VirtualKey  # noqa: E402
from llm_gateway.core.security import (  # noqa: E402
    encrypt_api_key,
    generate_virtual_key,
    hash_virtual_key,
)

ADMIN_HEADERS = {"X-Admin-Key": "test-admin-key"}

REDIS_USERS = [
    "llm_gateway.main",
    "llm_gateway.apps.tenants.services",
    "llm_gateway.apps.inference.ratelimit",
    "llm_gateway.apps.conversations.services",
    "llm_gateway.apps.usage.routes",
]


@pytest.fixture
def redis(monkeypatch):
    fake = fakeredis.aioredis.FakeRedis(decode_responses=True)
    import importlib

    for name in REDIS_USERS:
        module = importlib.import_module(name)
        monkeypatch.setattr(module, "get_redis", lambda: fake)
    # The rate limiter caches its registered Lua script per client.
    monkeypatch.setattr("llm_gateway.apps.inference.ratelimit._script", None)
    return fake


@pytest.fixture
async def engine(monkeypatch):
    eng = create_async_engine(
        "sqlite+aiosqlite://",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    async with eng.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    monkeypatch.setattr("llm_gateway.core.db.get_async_engine", lambda: eng)
    monkeypatch.setattr(
        "llm_gateway.core.db.get_async_reader_engine", lambda: eng
    )
    yield eng
    await eng.dispose()


@pytest.fixture
async def session(engine):
    async with AsyncSession(engine, expire_on_commit=False) as s:
        yield s


@pytest.fixture
def published(monkeypatch):
    """Usage events and summary jobs that would have gone to RabbitMQ."""
    events: dict[str, list] = {"logs": [], "summaries": []}

    async def fake_publish(event):
        events["logs"].append(event)

    monkeypatch.setattr(
        "llm_gateway.apps.inference.services.publish_request_log",
        fake_publish,
    )
    from llm_gateway.apps.conversations.tasks import summarize_conversation

    monkeypatch.setattr(
        summarize_conversation,
        "apply_async",
        lambda args=None, **kw: events["summaries"].append(args),
    )
    return events


@pytest.fixture
async def mock_model(session) -> VendorModel:
    vendor = Vendor(name="mock", api_key=encrypt_api_key("x"), is_active=True)
    session.add(vendor)
    await session.flush()
    tier = VendorTier(name="default", vendor_id=vendor.id)
    session.add(tier)
    await session.flush()
    model = VendorModel(
        name="mock-1",
        vendor_id=vendor.id,
        tier_id=tier.id,
        price_per_m_input_tokens=Decimal("1"),
        price_per_m_output_tokens=Decimal("2"),
        price_per_m_cached_tokens=Decimal("0.5"),
        price_per_m_cache_writes_tokens=Decimal("1.25"),
        context_window=8000,
        is_active=True,
    )
    session.add(model)
    await session.commit()
    return model


@pytest.fixture
def make_key(session):
    """Create a tenant + virtual key; returns (raw_key, tenant, key)."""
    counter = {"n": 0}

    async def _make(budget=None, **key_fields):
        counter["n"] += 1
        tenant = Tenant(
            name=f"tenant-{counter['n']}", monthly_budget_usd=budget
        )
        session.add(tenant)
        await session.flush()
        raw = generate_virtual_key()
        vkey = VirtualKey(
            tenant_id=tenant.id,
            name="test",
            key_prefix=raw[:8],
            key_hash=hash_virtual_key(raw),
            **key_fields,
        )
        session.add(vkey)
        await session.commit()
        return raw, tenant, vkey

    return _make


@pytest.fixture
async def client(redis, engine, published):
    from llm_gateway.main import app

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test"
    ) as c:
        yield c


def bearer(raw_key: str) -> dict:
    return {"Authorization": f"Bearer {raw_key}"}
