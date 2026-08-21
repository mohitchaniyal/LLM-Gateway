from fastapi import APIRouter

from llm_gateway.apps.config import schemas, services
from llm_gateway.apps.config.dependencies import VendorDep
from llm_gateway.core.dependencies import AsyncSessionDep

config_router = APIRouter(
    prefix="/config",
    tags=["config"],
    responses={404: {"description": "Not found"}},
)


# Vendors Routes
@config_router.post(
    "/vendors", status_code=201, response_model=schemas.VendorOut
)
async def add_vendor(payload: schemas.VendorIn, session: AsyncSessionDep):
    return await services.VendorService.create_vendor(
        name=payload.name,
        api_key=payload.api_key,
        is_active=payload.is_active,
        session=session,
    )


@config_router.get(
    "/vendors", status_code=200, response_model=list[schemas.VendorOut]
)
async def get_vendors(session: AsyncSessionDep):
    return await services.VendorService.get_vendors(session=session)


@config_router.get(
    "/vendors/{vendor_id}", status_code=200, response_model=schemas.VendorOut
)
async def get_vendor(vendor: VendorDep):
    return vendor


@config_router.delete(
    "/vendors/{vendor_id}", status_code=200, response_model=schemas.VendorOut
)
async def delete_vendor(vendor: VendorDep, session: AsyncSessionDep):
    await session.delete(vendor)
    await session.commit()
    return vendor


# Vendor Tiers Routes


@config_router.post(
    "/vendors/{vendor_id}/vendor-tiers",
    status_code=201,
    response_model=schemas.VendorTierOut,
)
async def add_vendor_tiers(
    payload: schemas.VendorTierIn, vendor: VendorDep, session: AsyncSessionDep
):
    return await services.VendorTierService.create_vendor_tier(
        vendor_id=vendor.id,  # type: ignore
        name=payload.name,
        session=session,
    )


@config_router.get(
    "/vendors/{vendor_id}/vendor-tiers",
    status_code=200,
    response_model=list[schemas.VendorTierOut],
)
async def get_vendor_tiers(vendor: VendorDep, session: AsyncSessionDep):
    return await services.VendorTierService.get_vendor_tiers(
        vendor_id=vendor.id,  # type: ignore
        session=session,
    )


# @config_router.post(
#     "/models", status_code=201, response_model=schemas.VendorOut
# )
# async def add_model(payload: schemas.ModelIn, session: AsyncSessionDep):
#     return await VendorService.create_vendor(
#         name=payload.name,
#         api_key=payload.api_key,
#         is_active=payload.is_active,
#         session=session,
#     )


# @config_router.get("/vendors", status_code=200, response_model=list[VendorOut])
# async def get_vendors(session: AsyncSessionDep):
#     return await VendorService.get_vendors(session=session)


# @config_router.get(
#     "/vendors/{vendor_id}", status_code=200, response_model=VendorOut
# )
# async def get_vendor(vendor: VendorDep):
#     return vendor


# @config_router.delete(
#     "/vendors/{vendor_id}", status_code=200, response_model=VendorOut
# )
# async def delete_vendor(vendor: VendorDep, session: AsyncSessionDep):
#     await session.delete(vendor)
#     await session.commit()
#     return vendor
