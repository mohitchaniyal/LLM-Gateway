import uuid
from datetime import datetime

from sqlalchemy import Column, DateTime, Text, UniqueConstraint
from sqlmodel import Field, SQLModel

from llm_gateway.common.helpers import ist_now
from llm_gateway.common.models import TimestampMixin


class Conversation(TimestampMixin, table=True):
    __tablename__: str = "conversations"  # type: ignore

    # UUID, never sequential, so ids cannot be guessed
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", nullable=False, index=True)
    virtual_key_id: int = Field(foreign_key="virtual_keys.id", nullable=False)
    system_prompt: str | None = Field(
        default=None, sa_column=Column(Text, nullable=True)
    )
    # Running summary of messages with seq <= summary_until_seq
    summary: str | None = Field(
        default=None, sa_column=Column(Text, nullable=True)
    )
    summary_until_seq: int = Field(default=0, nullable=False)
    message_count: int = Field(default=0, nullable=False)
    total_tokens: int = Field(default=0, nullable=False)
    is_deleted: bool = Field(default=False, nullable=False)


class Message(SQLModel, table=True):
    __tablename__: str = "messages"  # type: ignore
    __table_args__ = (
        UniqueConstraint("conversation_id", "seq", name="uq_messages_seq"),
    )

    id: int | None = Field(primary_key=True, default=None)
    conversation_id: uuid.UUID = Field(
        foreign_key="conversations.id", nullable=False, index=True
    )
    seq: int = Field(nullable=False)
    role: str = Field(nullable=False)  # user | assistant
    content: str = Field(sa_column=Column(Text, nullable=False))
    model_name: str | None = None
    tokens: int = Field(default=0, nullable=False)
    request_id: str | None = None
    created_at: datetime = Field(
        default_factory=ist_now,
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
