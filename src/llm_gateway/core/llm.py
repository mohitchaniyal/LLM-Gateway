"""Provider adapters. Every provider exposes the same streaming interface:
an async iterator of `Delta` (text) events followed by one `Done` event
carrying normalised token usage."""

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Protocol

import httpx

from llm_gateway.core.config import get_settings


@dataclass
class ChatMessage:
    role: str  # system | user | assistant
    content: str


@dataclass
class Usage:
    input_tokens: int = 0  # uncached input tokens
    output_tokens: int = 0
    cached_tokens: int = 0  # input tokens served from the prompt cache
    cache_write_tokens: int = 0

    @property
    def total(self) -> int:
        return (
            self.input_tokens
            + self.output_tokens
            + self.cached_tokens
            + self.cache_write_tokens
        )


@dataclass
class Delta:
    text: str


@dataclass
class Done:
    usage: Usage = field(default_factory=Usage)
    finish_reason: str | None = None


@dataclass
class Completion:
    text: str
    usage: Usage
    finish_reason: str | None


class ProviderError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


class Provider(Protocol):
    def stream(
        self,
        *,
        model: str,
        messages: list[ChatMessage],
        max_tokens: int,
        temperature: float | None,
    ) -> AsyncIterator[Delta | Done]: ...


def estimate_tokens(text: str) -> int:
    """Rough estimate (~4 chars per token). Used for rate-limit
    reservations and context budgeting, never for billing."""
    return len(text) // 4 + 1


def estimate_messages_tokens(messages: list[ChatMessage]) -> int:
    return sum(estimate_tokens(m.content) + 4 for m in messages)


@lru_cache
def get_http_client() -> httpx.AsyncClient:
    """Shared client for the API process (connection pooling)."""
    return httpx.AsyncClient(
        timeout=httpx.Timeout(get_settings().PROVIDER_TIMEOUT_SECONDS)
    )


async def _raise_for_status(resp: httpx.Response) -> None:
    if resp.status_code >= 400:
        body = (await resp.aread()).decode(errors="replace")
        raise ProviderError(resp.status_code, body[:1000])


async def _sse_data(resp: httpx.Response) -> AsyncIterator[str]:
    async for line in resp.aiter_lines():
        if line.startswith("data:"):
            yield line[5:].strip()


class OpenAIProvider:
    base_url = "https://api.openai.com/v1"

    def __init__(self, api_key: str, client: httpx.AsyncClient):
        self.api_key = api_key
        self.client = client

    async def stream(self, *, model, messages, max_tokens, temperature):
        payload: dict = {
            "model": model,
            "messages": [
                {"role": m.role, "content": m.content} for m in messages
            ],
            "max_completion_tokens": max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if temperature is not None:
            payload["temperature"] = temperature

        usage = Usage()
        finish_reason = None
        async with self.client.stream(
            "POST",
            f"{self.base_url}/chat/completions",
            json=payload,
            headers={"Authorization": f"Bearer {self.api_key}"},
        ) as resp:
            await _raise_for_status(resp)
            async for data in _sse_data(resp):
                if data == "[DONE]":
                    break
                chunk = json.loads(data)
                for choice in chunk.get("choices") or []:
                    text = (choice.get("delta") or {}).get("content")
                    if text:
                        yield Delta(text)
                    if choice.get("finish_reason"):
                        finish_reason = choice["finish_reason"]
                if u := chunk.get("usage"):
                    cached = (u.get("prompt_tokens_details") or {}).get(
                        "cached_tokens"
                    ) or 0
                    usage = Usage(
                        input_tokens=u.get("prompt_tokens", 0) - cached,
                        output_tokens=u.get("completion_tokens", 0),
                        cached_tokens=cached,
                    )
        yield Done(usage=usage, finish_reason=finish_reason)


class AnthropicProvider:
    base_url = "https://api.anthropic.com/v1"

    def __init__(self, api_key: str, client: httpx.AsyncClient):
        self.api_key = api_key
        self.client = client

    async def stream(self, *, model, messages, max_tokens, temperature):
        system = "\n\n".join(m.content for m in messages if m.role == "system")
        payload: dict = {
            "model": model,
            "max_tokens": max_tokens,
            "messages": [
                {"role": m.role, "content": m.content}
                for m in messages
                if m.role != "system"
            ],
            "stream": True,
        }
        if system:
            payload["system"] = system
        if temperature is not None:
            payload["temperature"] = temperature

        usage = Usage()
        finish_reason = None
        async with self.client.stream(
            "POST",
            f"{self.base_url}/messages",
            json=payload,
            headers={
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
            },
        ) as resp:
            await _raise_for_status(resp)
            async for data in _sse_data(resp):
                event = json.loads(data)
                match event.get("type"):
                    case "message_start":
                        u = event["message"].get("usage") or {}
                        usage.input_tokens = u.get("input_tokens", 0)
                        usage.cached_tokens = (
                            u.get("cache_read_input_tokens") or 0
                        )
                        usage.cache_write_tokens = (
                            u.get("cache_creation_input_tokens") or 0
                        )
                        usage.output_tokens = u.get("output_tokens", 0)
                    case "content_block_delta":
                        delta = event.get("delta") or {}
                        if delta.get("type") == "text_delta":
                            yield Delta(delta["text"])
                    case "message_delta":
                        u = event.get("usage") or {}
                        if "output_tokens" in u:
                            usage.output_tokens = u["output_tokens"]
                        stop = (event.get("delta") or {}).get("stop_reason")
                        finish_reason = stop or finish_reason
                    case "error":
                        err = event.get("error") or {}
                        raise ProviderError(502, err.get("message", data))
        yield Done(usage=usage, finish_reason=finish_reason)


class MockProvider:
    """Echo provider for local testing and load tests: no API key or
    network needed. Create a vendor named "mock" to use it."""

    def __init__(self, *args, **kwargs):
        pass

    async def stream(self, *, model, messages, max_tokens, temperature):
        last_user = next(
            (m.content for m in reversed(messages) if m.role == "user"), ""
        )
        said = last_user if len(last_user) <= 120 else last_user[:120] + "..."
        reply = (
            f"[mock:{model}] I can see {len(messages)} message(s) of "
            f"context. You said: {said}"
        )
        for word in reply.split(" "):
            await asyncio.sleep(0.01)
            yield Delta(word + " ")
        yield Done(
            usage=Usage(
                input_tokens=estimate_messages_tokens(messages),
                output_tokens=estimate_tokens(reply),
            ),
            finish_reason="stop",
        )


PROVIDERS: dict[str, type] = {
    "openai": OpenAIProvider,
    "anthropic": AnthropicProvider,
    "mock": MockProvider,
}


def get_provider(
    vendor_name: str, api_key: str, client: httpx.AsyncClient | None = None
) -> Provider:
    cls = PROVIDERS.get(vendor_name.lower())
    if cls is None:
        raise ProviderError(
            400,
            f"Vendor '{vendor_name}' has no adapter; "
            f"supported: {', '.join(PROVIDERS)}",
        )
    return cls(api_key, client or get_http_client())


async def complete(
    provider: Provider,
    *,
    model: str,
    messages: list[ChatMessage],
    max_tokens: int,
    temperature: float | None = None,
) -> Completion:
    parts: list[str] = []
    done = Done()
    async for event in provider.stream(
        model=model,
        messages=messages,
        max_tokens=max_tokens,
        temperature=temperature,
    ):
        if isinstance(event, Delta):
            parts.append(event.text)
        else:
            done = event
    return Completion("".join(parts), done.usage, done.finish_reason)
