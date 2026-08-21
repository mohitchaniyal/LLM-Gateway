from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from llm_gateway.apps.config.models import Vendor, VendorTier
from llm_gateway.common.exceptions import (
    ResourceAlreadyExistException,
    ResourceNotFoundException,
)
from llm_gateway.core.security import encrypt_api_key


class VendorService:
    @staticmethod
    async def create_vendor(
        *,
        name: str,
        api_key: str,
        is_active: bool,
        session: AsyncSession,
    ):
        await VendorService.vendor_exist(
            name=name, session=session, raise_exception=True
        )

        vendor = Vendor(
            name=name,
            api_key=encrypt_api_key(api_key=api_key),
            is_active=is_active,
        )

        session.add(vendor)

        await session.commit()
        await session.refresh(vendor)

        return vendor

    @staticmethod
    async def vendor_exist(
        *,
        name: str,
        session: AsyncSession,
        raise_exception: bool = False,
        raise_exception_on_exist: bool = True,
    ) -> bool:

        statement = select(Vendor).where(Vendor.name == name)
        result = await session.exec(statement)
        vendor = result.first()
        if raise_exception:
            if raise_exception_on_exist and vendor:
                raise ResourceAlreadyExistException(
                    resource="Vendor", name=name
                )

            if not raise_exception_on_exist and not vendor:
                raise ResourceNotFoundException(resource="Vendor")

        return vendor is not None

    @staticmethod
    async def get_vendors(*, session: AsyncSession) -> list[Vendor]:
        statement = select(Vendor).order_by(Vendor.name)
        result = await session.exec(statement)
        vendors = list(result.all())
        if not vendors:
            raise ResourceNotFoundException(resource="Vendors")
        return vendors

    @staticmethod
    async def get_vendor(*, vendor_id: int, session: AsyncSession) -> Vendor:
        stetement = select(Vendor).where(Vendor.id == vendor_id)
        result = await session.exec(stetement)
        vendor = result.first()
        if not vendor:
            raise ResourceNotFoundException(
                resource="Vendor", name=str(vendor_id)
            )
        return vendor

    # @staticmethod
    # async def delete_vendor(*,vendor_id,session):
    #     vendor =


class VendorTierService:
    @staticmethod
    async def create_vendor_tier(
        *, vendor_id: int, name: str, session: AsyncSession
    ):
        await VendorTierService.vendor_tier_exist(
            name=name, vendor_id=vendor_id, session=session
        )
        vendor = VendorTier(vendor_id=vendor_id, name=name)
        session.add(vendor)
        await session.commit()
        await session.refresh(vendor)
        return vendor

    @staticmethod
    async def vendor_tier_exist(
        *,
        vendor_id: int,
        name: str,
        session: AsyncSession,
        raise_exception: bool = False,
        raise_exception_on_exist: bool = True,
    ):
        statement = select(VendorTier).where(
            VendorTier.name == name, VendorTier.vendor_id == vendor_id
        )
        result = await session.exec(statement)
        vendor_tier = result.first()
        if raise_exception:
            if raise_exception_on_exist and vendor_tier:
                raise ResourceAlreadyExistException(
                    resource="Vendor Tier", name=name
                )

            if not raise_exception_on_exist and not vendor_tier:
                raise ResourceNotFoundException(resource="Vendor Tier")

        return vendor_tier is not None

    @staticmethod
    async def get_vendor_tiers(
        *, vendor_id: int, session: AsyncSession
    ) -> list[VendorTier]:
        statement = (
            select(VendorTier)
            .where(VendorTier.vendor_id == vendor_id)
            .order_by(VendorTier.name)
        )
        result = await session.exec(statement)
        vendor_tiers = list(result.all())
        if not vendor_tiers:
            raise ResourceNotFoundException(resource="Vendor Tiers")
        return vendor_tiers


class VendorModelsService:
    @staticmethod
    async def create_vendor_model(
        *,
        vendor_id: int,
        name: str,
        price_per_m_input_tokens: Decimal,
        price_per_m_output_tokens: Decimal,
        price_per_m_cached_tokens: Decimal,
        price_per_m_cache_writes_tokens: Decimal,
        tier: str,
        session: AsyncSession,
    ):
        await VendorTierService.vendor_tier_exist(
            name=name, vendor_id=vendor_id, session=session
        )
        vendor = VendorTier(vendor_id=vendor_id, name=name)
        session.add(vendor)
        await session.commit()
        await session.refresh(vendor)
        return vendor

    @staticmethod
    async def vendor_tier_exist(
        *,
        vendor_id: int,
        name: str,
        session: AsyncSession,
        raise_exception: bool = False,
        raise_exception_on_exist: bool = True,
    ):
        statement = select(VendorTier).where(
            VendorTier.name == name, VendorTier.vendor_id == vendor_id
        )
        result = await session.exec(statement)
        vendor_tier = result.first()
        if raise_exception:
            if raise_exception_on_exist and vendor_tier:
                raise ResourceAlreadyExistException(
                    resource="Vendor Tier", name=name
                )

            if not raise_exception_on_exist and not vendor_tier:
                raise ResourceNotFoundException(resource="Vendor Tier")

        return vendor_tier is not None

    @staticmethod
    async def get_vendor_tiers(
        *, vendor_id: int, session: AsyncSession
    ) -> list[VendorTier]:
        statement = (
            select(VendorTier)
            .where(VendorTier.vendor_id == vendor_id)
            .order_by(VendorTier.name)
        )
        result = await session.exec(statement)
        vendor_tiers = list(result.all())
        if not vendor_tiers:
            raise ResourceNotFoundException(resource="Vendor Tiers")
        return vendor_tiers
