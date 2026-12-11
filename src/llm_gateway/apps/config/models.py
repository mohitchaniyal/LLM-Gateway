from datetime import datetime
from decimal import Decimal

from sqlalchemy import Column, DateTime
from sqlmodel import (
    Field,
    Relationship,
    SQLModel,
)

from llm_gateway.common.helpers import ist_now


class Vendor(SQLModel, table=True):
    __tablename__: str = "vendors"  # type: ignore

    id: int | None = Field(primary_key=True, default=None)
    name: str = Field(unique=True, nullable=False)
    api_key: str = Field(nullable=False)
    created_at: datetime = Field(
        default_factory=ist_now,
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
    updated_at: datetime = Field(
        default_factory=ist_now,
        sa_column=Column(
            DateTime(timezone=True),
            nullable=False,
            onupdate=ist_now,
        ),
    )

    is_deleted: bool = Field(default=False, nullable=False)
    is_active: bool = Field(default=False, nullable=False)

    models: list["VendorModel"] = Relationship(
        back_populates="vendor",
        sa_relationship_kwargs={
            "cascade": "all, delete-orphan",
            "lazy": "selectin",
        },
    )
    tiers: list["VendorTier"] = Relationship(
        back_populates="vendor",
        sa_relationship_kwargs={
            "cascade": "all, delete-orphan",
            "lazy": "selectin",
        },
    )


class VendorTier(SQLModel, table=True):
    __tablename__: str = "vendor_tiers"  # type: ignore
    id: int | None = Field(primary_key=True, default=None)
    name: str
    created_at: datetime = Field(
        default_factory=ist_now,
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
    updated_at: datetime = Field(
        default_factory=ist_now,
        sa_column=Column(
            DateTime(timezone=True),
            nullable=False,
            onupdate=ist_now,
        ),
    )

    is_deleted: bool = Field(default=False, nullable=False)
    is_active: bool = Field(default=False, nullable=False)

    vendor_id: int = Field(foreign_key="vendors.id", nullable=False)

    vendor: Vendor = Relationship(back_populates="tiers")

    models: list["VendorModel"] = Relationship(
        back_populates="tier",
        sa_relationship_kwargs={
            "cascade": "all, delete-orphan",
            "lazy": "selectin",
        },
    )


class VendorModel(SQLModel, table=True):
    __tablename__: str = "vendor_models"  # type: ignore
    id: int | None = Field(primary_key=True, default=None)
    name: str = Field(nullable=False)

    price_per_m_input_tokens: Decimal
    price_per_m_output_tokens: Decimal
    price_per_m_cached_tokens: Decimal
    price_per_m_cache_writes_tokens: Decimal
    context_window: int = Field(default=128_000, nullable=False)

    vendor_id: int = Field(
        foreign_key="vendors.id",
        nullable=False,
    )

    vendor: Vendor = Relationship(back_populates="models")

    tier_id: int = Field(
        foreign_key="vendor_tiers.id",
        nullable=False,
    )

    tier: VendorTier = Relationship(back_populates="models")
    created_at: datetime = Field(
        default_factory=ist_now,
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
    updated_at: datetime = Field(
        default_factory=ist_now,
        sa_column=Column(
            DateTime(timezone=True),
            nullable=False,
            onupdate=ist_now,
        ),
    )

    is_deleted: bool = Field(default=False, nullable=False)
    is_active: bool = Field(default=False, nullable=False)
