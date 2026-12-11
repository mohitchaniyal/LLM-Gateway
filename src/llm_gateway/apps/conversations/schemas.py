import uuid
from datetime import datetime

from pydantic import BaseModel, Field, model_validator


class ChatRequest(BaseModel):
    # Omit to start a new conversation
    conversation_id: uuid.UUID | None = None
    model: str
    message: str = Field(min_length=1)
    # Only used when a conversation is created; later turns reuse it
    system: str | None = None
    max_tokens: int | None = Field(default=None, gt=0)
    temperature: float | None = Field(default=None, ge=0, le=2)
    stream: bool = False
    # Tried once if `model` fails before answering (outage, 429, timeout)
    fallback_model: str | None = None

    @model_validator(mode="after")
    def fallback_differs(self):
        if self.fallback_model == self.model:
            raise ValueError("fallback_model must differ from model")
        return self


class AssistantMessage(BaseModel):
    role: str = "assistant"
    content: str


class TurnUsage(BaseModel):
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    cost_usd: float


class ContextInfo(BaseModel):
    messages_sent: int
    tokens: int
    truncated: bool
    summary_used: bool


class ChatResponse(BaseModel):
    conversation_id: uuid.UUID
    request_id: str
    model: str
    message: AssistantMessage
    finish_reason: str | None
    usage: TurnUsage
    context: ContextInfo
    # The requested model that failed, when the fallback answered
    fallback_from: str | None = None


class ConversationOut(BaseModel):
    id: uuid.UUID
    virtual_key_id: int
    system_prompt: str | None
    summary: str | None
    message_count: int
    total_tokens: int
    created_at: datetime
    updated_at: datetime


class MessageOut(BaseModel):
    seq: int
    role: str
    content: str
    model_name: str | None
    tokens: int
    request_id: str | None
    created_at: datetime
