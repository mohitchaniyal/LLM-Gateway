from datetime import datetime

from sqlalchemy import DateTime
from sqlmodel import Field, SQLModel

from llm_gateway.common.helpers import ist_now


class TimestampMixin(SQLModel):
    created_at: datetime = Field(
        default_factory=ist_now,
        sa_type=DateTime(timezone=True),  # type: ignore[call-overload]
        nullable=False,
    )
    updated_at: datetime = Field(
        default_factory=ist_now,
        sa_type=DateTime(timezone=True),  # type: ignore[call-overload]
        nullable=False,
        sa_column_kwargs={"onupdate": ist_now},
    )
