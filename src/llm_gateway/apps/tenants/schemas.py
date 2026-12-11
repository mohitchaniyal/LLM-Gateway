from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, Field


class TenantIn(BaseModel):
    name: str
    monthly_budget_usd: Decimal | None = None


class TenantUpdate(BaseModel):
    name: str | None = None
    is_active: bool | None = None
    monthly_budget_usd: Decimal | None = None


class TenantOut(BaseModel):
    id: int
    name: str
    is_active: bool
    monthly_budget_usd: Decimal | None
    created_at: datetime


class VirtualKeyIn(BaseModel):
    name: str
    allowed_models: list[str] | None = None
    rpm_limit: int | None = Field(default=None, gt=0)
    tpm_limit: int | None = Field(default=None, gt=0)
    expires_at: datetime | None = None


class VirtualKeyUpdate(BaseModel):
    name: str | None = None
    allowed_models: list[str] | None = None
    rpm_limit: int | None = Field(default=None, gt=0)
    tpm_limit: int | None = Field(default=None, gt=0)
    expires_at: datetime | None = None
    is_active: bool | None = None


class VirtualKeyOut(BaseModel):
    id: int
    tenant_id: int
    name: str
    key_prefix: str
    allowed_models: list[str] | None
    rpm_limit: int | None
    tpm_limit: int | None
    expires_at: datetime | None
    is_active: bool
    created_at: datetime


class VirtualKeyCreated(VirtualKeyOut):
    # Returned once, at creation. Store it; it cannot be retrieved again.
    key: str
