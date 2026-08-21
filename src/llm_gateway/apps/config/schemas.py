from decimal import Decimal

from pydantic import BaseModel


class VendorIn(BaseModel):
    name: str
    api_key: str
    is_active: bool


class VendorOut(BaseModel):
    id: int
    name: str
    api_key: str
    tiers: list[VendorTierOut]


class VendorTierIn(BaseModel):
    name: str


class VendorTierOut(BaseModel):
    id: int
    name: str


class ModelIn(BaseModel):
    name: str
    price_per_m_input_tokens: Decimal
    price_per_m_output_tokens: Decimal
    price_per_m_cached_tokens: Decimal
    price_per_m_cache_writes_tokens: Decimal


class ModelOut(BaseModel):
    id: str
    name: str
    price_per_m_input_tokens: Decimal
    price_per_m_output_tokens: Decimal
    price_per_m_cached_tokens: Decimal
    price_per_m_cache_writes_tokens: Decimal
    tier: str
    vendor_id: int
