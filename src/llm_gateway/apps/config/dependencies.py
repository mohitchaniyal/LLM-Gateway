from typing import Annotated

from fastapi import Depends

from llm_gateway.apps.config.models import Vendor
from llm_gateway.apps.config.services import VendorService
from llm_gateway.core.dependencies import AsyncSessionDep


# DB Model Dependencies
async def VendorDepInjection(vendor_id: int, session: AsyncSessionDep):
    return await VendorService.get_vendor(vendor_id=vendor_id, session=session)


VendorDep = Annotated[Vendor, Depends(VendorDepInjection)]
