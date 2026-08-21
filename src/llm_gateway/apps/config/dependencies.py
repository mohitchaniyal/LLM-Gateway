from typing import Annotated

from fastapi import Depends

from llm_gateway.apps.config.models import Vendor, VendorTier
from llm_gateway.apps.config.services import VendorService, VendorTierService
from llm_gateway.core.dependencies import AsyncSessionDep


# DB Model Dependencies
async def VendorDepInjection(vendor_id: int, session: AsyncSessionDep):
    return await VendorService.get_vendor(vendor_id=vendor_id, session=session)


async def VendorTierDepInjection(
    vendor_id: int, tier_id: int, session: AsyncSessionDep
):
    return await VendorTierService.get_vendor_tier(
        vendor_id=vendor_id,
        tier_id=tier_id,
        session=session,
    )


VendorDep = Annotated[Vendor, Depends(VendorDepInjection)]
VendorTierDep = Annotated[VendorTier, Depends(VendorTierDepInjection)]
