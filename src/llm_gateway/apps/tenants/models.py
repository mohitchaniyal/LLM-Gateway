from datetime import datetime
from decimal import Decimal

from sqlalchemy import JSON, Column, DateTime
from sqlmodel import Field, Relationship

from llm_gateway.common.models import TimestampMixin


class Tenant(TimestampMixin, table=True):
    __tablename__: str = "tenants"  # type: ignore

    id: int | None = Field(primary_key=True, default=None)
    name: str = Field(unique=True, nullable=False)
    is_active: bool = Field(default=True, nullable=False)
    # None = no budget limit
    monthly_budget_usd: Decimal | None = Field(default=None)

    keys: list["VirtualKey"] = Relationship(
        back_populates="tenant",
        sa_relationship_kwargs={"lazy": "selectin"},
    )


class VirtualKey(TimestampMixin, table=True):
    __tablename__: str = "virtual_keys"  # type: ignore

    id: int | None = Field(primary_key=True, default=None)
    tenant_id: int = Field(foreign_key="tenants.id", nullable=False, index=True)
    name: str = Field(nullable=False)
    # First characters of the key, safe to show in UIs and logs
    key_prefix: str = Field(nullable=False)
    # SHA-256 of the full key; the key itself is never stored
    key_hash: str = Field(nullable=False, unique=True, index=True)
    # Model names this key may use; None = all models
    allowed_models: list[str] | None = Field(
        default=None, sa_column=Column(JSON, nullable=True)
    )
    # None = unlimited
    rpm_limit: int | None = Field(default=None)
    tpm_limit: int | None = Field(default=None)
    expires_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    is_active: bool = Field(default=True, nullable=False)

    tenant: Tenant = Relationship(back_populates="keys")
