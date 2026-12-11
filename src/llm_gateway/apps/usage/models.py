import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Column, DateTime, Index, Numeric, UniqueConstraint
from sqlmodel import Field, SQLModel

from llm_gateway.common.helpers import ist_now


class RequestLog(SQLModel, table=True):
    """One row per gateway request; written by the Celery worker."""

    __tablename__: str = "request_logs"  # type: ignore
    __table_args__ = (
        Index("ix_request_logs_tenant_created", "tenant_id", "created_at"),
    )

    id: int | None = Field(primary_key=True, default=None)
    request_id: str = Field(unique=True, nullable=False)
    trace_id: str | None = None
    tenant_id: int = Field(foreign_key="tenants.id", nullable=False)
    virtual_key_id: int = Field(foreign_key="virtual_keys.id", nullable=False)
    conversation_id: uuid.UUID | None = Field(default=None, index=True)
    vendor_name: str
    model_name: str
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: Decimal = Field(
        default=Decimal(0), sa_column=Column(Numeric(14, 8), nullable=False)
    )
    latency_ms: int = 0
    kind: str = Field(default="chat", nullable=False)  # chat | summary
    status: str  # success | error
    error: str | None = None
    created_at: datetime = Field(
        default_factory=ist_now,
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )


class UsageDaily(SQLModel, table=True):
    """Daily rollup per tenant/key/model; rebuilt by `rollup_usage`."""

    __tablename__: str = "usage_daily"  # type: ignore
    __table_args__ = (
        UniqueConstraint(
            "day",
            "tenant_id",
            "virtual_key_id",
            "model_name",
            name="uq_usage_daily_bucket",
        ),
    )

    id: int | None = Field(primary_key=True, default=None)
    day: date = Field(nullable=False, index=True)
    tenant_id: int = Field(foreign_key="tenants.id", nullable=False)
    virtual_key_id: int = Field(foreign_key="virtual_keys.id", nullable=False)
    model_name: str
    requests: int = 0
    errors: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    cost_usd: Decimal = Field(
        default=Decimal(0), sa_column=Column(Numeric(14, 8), nullable=False)
    )
