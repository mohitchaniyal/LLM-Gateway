from datetime import UTC, datetime

from pydantic import BaseModel
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from llm_gateway.apps.tenants.models import Tenant, VirtualKey
from llm_gateway.common.exceptions import (
    ResourceAlreadyExistException,
    ResourceNotFoundException,
)
from llm_gateway.core.config import get_settings
from llm_gateway.core.redis import get_redis
from llm_gateway.core.security import generate_virtual_key, hash_virtual_key


def key_cache_name(key_hash: str) -> str:
    return f"vk:{key_hash}"


class AuthContext(BaseModel):
    """What the hot path needs to know about a caller; cached in Redis."""

    key_id: int
    key_prefix: str
    tenant_id: int
    tenant_name: str
    allowed_models: list[str] | None
    rpm_limit: int | None
    tpm_limit: int | None
    monthly_budget_usd: float | None
    expires_at: datetime | None


class TenantService:
    @staticmethod
    async def create(
        *, name: str, monthly_budget_usd, session: AsyncSession
    ) -> Tenant:
        existing = await session.exec(select(Tenant).where(Tenant.name == name))
        if existing.first():
            raise ResourceAlreadyExistException(resource="Tenant", name=name)
        tenant = Tenant(name=name, monthly_budget_usd=monthly_budget_usd)
        session.add(tenant)
        await session.commit()
        await session.refresh(tenant)
        return tenant

    @staticmethod
    async def list(*, session: AsyncSession) -> list[Tenant]:
        result = await session.exec(select(Tenant).order_by(Tenant.name))
        return list(result.all())

    @staticmethod
    async def get(*, tenant_id: int, session: AsyncSession) -> Tenant:
        tenant = await session.get(Tenant, tenant_id)
        if not tenant:
            raise ResourceNotFoundException("Tenant", str(tenant_id))
        return tenant

    @staticmethod
    async def update(
        *, tenant: Tenant, changes: dict, session: AsyncSession
    ) -> Tenant:
        for field, value in changes.items():
            setattr(tenant, field, value)
        session.add(tenant)
        await session.commit()
        await session.refresh(tenant)
        # Budget / active flag are cached per key: drop them all.
        await invalidate_keys([k.key_hash for k in tenant.keys])
        return tenant


class VirtualKeyService:
    @staticmethod
    async def create(
        *, tenant: Tenant, data: dict, session: AsyncSession
    ) -> tuple[VirtualKey, str]:
        raw_key = generate_virtual_key()
        vkey = VirtualKey(
            tenant_id=tenant.id,  # type: ignore[arg-type]
            key_prefix=raw_key[:8],
            key_hash=hash_virtual_key(raw_key),
            **data,
        )
        session.add(vkey)
        await session.commit()
        await session.refresh(vkey)
        return vkey, raw_key

    @staticmethod
    async def list_for_tenant(
        *, tenant_id: int, session: AsyncSession
    ) -> list[VirtualKey]:
        result = await session.exec(
            select(VirtualKey)
            .where(VirtualKey.tenant_id == tenant_id)
            .order_by(VirtualKey.id)  # type: ignore[arg-type]
        )
        return list(result.all())

    @staticmethod
    async def get(*, key_id: int, session: AsyncSession) -> VirtualKey:
        vkey = await session.get(VirtualKey, key_id)
        if not vkey:
            raise ResourceNotFoundException("Virtual Key", str(key_id))
        return vkey

    @staticmethod
    async def update(
        *, vkey: VirtualKey, changes: dict, session: AsyncSession
    ) -> VirtualKey:
        for field, value in changes.items():
            setattr(vkey, field, value)
        session.add(vkey)
        await session.commit()
        await session.refresh(vkey)
        await invalidate_keys([vkey.key_hash])
        return vkey

    @staticmethod
    async def resolve(
        *, raw_key: str, session: AsyncSession
    ) -> AuthContext | None:
        """Look a bearer key up: Redis first, Postgres on a miss."""
        key_hash = hash_virtual_key(raw_key)
        redis = get_redis()
        cached = await redis.get(key_cache_name(key_hash))
        if cached:
            return AuthContext.model_validate_json(cached)

        result = await session.exec(
            select(VirtualKey, Tenant)
            .join(Tenant)
            .where(
                VirtualKey.key_hash == key_hash,
                VirtualKey.is_active,
                Tenant.is_active,
            )
        )
        row = result.first()
        if not row:
            return None
        vkey, tenant = row
        ctx = AuthContext(
            key_id=vkey.id,  # type: ignore[arg-type]
            key_prefix=vkey.key_prefix,
            tenant_id=tenant.id,  # type: ignore[arg-type]
            tenant_name=tenant.name,
            allowed_models=vkey.allowed_models,
            rpm_limit=vkey.rpm_limit,
            tpm_limit=vkey.tpm_limit,
            monthly_budget_usd=(
                float(tenant.monthly_budget_usd)
                if tenant.monthly_budget_usd is not None
                else None
            ),
            expires_at=vkey.expires_at,
        )
        await redis.set(
            key_cache_name(key_hash),
            ctx.model_dump_json(),
            ex=get_settings().VIRTUAL_KEY_CACHE_TTL,
        )
        return ctx


def is_expired(ctx: AuthContext) -> bool:
    if ctx.expires_at is None:
        return False
    expires = ctx.expires_at
    if expires.tzinfo is None:  # treat naive timestamps as UTC
        expires = expires.replace(tzinfo=UTC)
    return expires <= datetime.now(UTC)


async def invalidate_keys(key_hashes: list[str]) -> None:
    if key_hashes:
        await get_redis().delete(*[key_cache_name(h) for h in key_hashes])
