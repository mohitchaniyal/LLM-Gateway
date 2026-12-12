from decimal import Decimal

from pydantic import BaseModel, field_validator

# Quotes that come along when a key is copied from docs, chat or a terminal
_KEY_WRAPPERS = "\"'`\u201c\u201d\u2018\u2019"


class VendorIn(BaseModel):
    name: str
    api_key: str
    is_active: bool

    @field_validator("api_key")
    @classmethod
    def clean_api_key(cls, value: str) -> str:
        # The key is sent in an HTTP header, which must be plain ASCII
        key = value.strip().strip(_KEY_WRAPPERS).strip()
        if not key:
            raise ValueError("API key is empty")
        if not key.isascii() or any(c.isspace() for c in key):
            raise ValueError(
                "API key contains spaces or non-ASCII characters "
                "(check for smart quotes from copy-paste)"
            )
        return key


class VendorOut(BaseModel):
    id: int
    name: str
    is_active: bool
    tiers: list[VendorTierOut]
    models: list[ModelOut]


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
    context_window: int = 128_000


class ModelOut(BaseModel):
    id: int
    name: str
    price_per_m_input_tokens: Decimal
    price_per_m_output_tokens: Decimal
    price_per_m_cached_tokens: Decimal
    price_per_m_cache_writes_tokens: Decimal
    context_window: int
    tier: VendorTierOut
    # vendor_id: int
