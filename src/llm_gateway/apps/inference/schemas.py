"""OpenAI-compatible request/response shapes for /v1/chat/completions."""

from typing import Literal

from pydantic import BaseModel, Field, model_validator

from llm_gateway.core.llm import ChatMessage, Usage


class ChatCompletionMessage(BaseModel):
    role: Literal["system", "developer", "user", "assistant"]
    # A string, or OpenAI-style content parts (text parts are kept)
    content: str | list[dict]

    def to_chat_message(self) -> ChatMessage:
        if isinstance(self.content, str):
            text = self.content
        else:
            text = "".join(
                part.get("text", "")
                for part in self.content
                if part.get("type") == "text"
            )
        role = "system" if self.role == "developer" else self.role
        return ChatMessage(role=role, content=text)


class ChatCompletionRequest(BaseModel):
    model: str
    messages: list[ChatCompletionMessage] = Field(min_length=1)
    max_tokens: int | None = Field(default=None, gt=0)
    max_completion_tokens: int | None = Field(default=None, gt=0)
    temperature: float | None = Field(default=None, ge=0, le=2)
    stream: bool = False
    # Gateway extension: tried once if `model` fails before answering
    fallback_model: str | None = None

    @model_validator(mode="after")
    def fallback_differs(self):
        if self.fallback_model == self.model:
            raise ValueError("fallback_model must differ from model")
        return self


def openai_usage(usage: Usage) -> dict:
    prompt = usage.input_tokens + usage.cached_tokens + usage.cache_write_tokens
    return {
        "prompt_tokens": prompt,
        "completion_tokens": usage.output_tokens,
        "total_tokens": prompt + usage.output_tokens,
        "prompt_tokens_details": {"cached_tokens": usage.cached_tokens},
    }


class ModelInfo(BaseModel):
    id: str
    object: str = "model"
    owned_by: str
    context_window: int


class ModelList(BaseModel):
    object: str = "list"
    data: list[ModelInfo]
