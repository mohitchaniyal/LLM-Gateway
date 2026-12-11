from fastapi import APIRouter

from llm_gateway.apps.tenants import schemas
from llm_gateway.apps.tenants.dependencies import AdminDep
from llm_gateway.apps.tenants.services import TenantService, VirtualKeyService
from llm_gateway.core.dependencies import AsyncSessionDep

tenants_router = APIRouter(
    prefix="/admin",
    tags=["admin: tenants & keys"],
    dependencies=[AdminDep],
)


@tenants_router.post(
    "/tenants", status_code=201, response_model=schemas.TenantOut
)
async def create_tenant(payload: schemas.TenantIn, session: AsyncSessionDep):
    return await TenantService.create(
        name=payload.name,
        monthly_budget_usd=payload.monthly_budget_usd,
        session=session,
    )


@tenants_router.get("/tenants", response_model=list[schemas.TenantOut])
async def list_tenants(session: AsyncSessionDep):
    return await TenantService.list(session=session)


@tenants_router.get("/tenants/{tenant_id}", response_model=schemas.TenantOut)
async def get_tenant(tenant_id: int, session: AsyncSessionDep):
    return await TenantService.get(tenant_id=tenant_id, session=session)


@tenants_router.patch("/tenants/{tenant_id}", response_model=schemas.TenantOut)
async def update_tenant(
    tenant_id: int, payload: schemas.TenantUpdate, session: AsyncSessionDep
):
    tenant = await TenantService.get(tenant_id=tenant_id, session=session)
    return await TenantService.update(
        tenant=tenant,
        changes=payload.model_dump(exclude_unset=True),
        session=session,
    )


@tenants_router.post(
    "/tenants/{tenant_id}/keys",
    status_code=201,
    response_model=schemas.VirtualKeyCreated,
)
async def create_key(
    tenant_id: int, payload: schemas.VirtualKeyIn, session: AsyncSessionDep
):
    tenant = await TenantService.get(tenant_id=tenant_id, session=session)
    vkey, raw_key = await VirtualKeyService.create(
        tenant=tenant, data=payload.model_dump(), session=session
    )
    return schemas.VirtualKeyCreated(**vkey.model_dump(), key=raw_key)


@tenants_router.get(
    "/tenants/{tenant_id}/keys",
    response_model=list[schemas.VirtualKeyOut],
)
async def list_keys(tenant_id: int, session: AsyncSessionDep):
    await TenantService.get(tenant_id=tenant_id, session=session)
    return await VirtualKeyService.list_for_tenant(
        tenant_id=tenant_id, session=session
    )


@tenants_router.patch("/keys/{key_id}", response_model=schemas.VirtualKeyOut)
async def update_key(
    key_id: int, payload: schemas.VirtualKeyUpdate, session: AsyncSessionDep
):
    vkey = await VirtualKeyService.get(key_id=key_id, session=session)
    return await VirtualKeyService.update(
        vkey=vkey,
        changes=payload.model_dump(exclude_unset=True),
        session=session,
    )


@tenants_router.delete("/keys/{key_id}", response_model=schemas.VirtualKeyOut)
async def revoke_key(key_id: int, session: AsyncSessionDep):
    vkey = await VirtualKeyService.get(key_id=key_id, session=session)
    return await VirtualKeyService.update(
        vkey=vkey, changes={"is_active": False}, session=session
    )
