"""Provider adapters: SSE parsing, usage normalisation, request shape and
error handling, against fake HTTP servers (httpx.MockTransport)."""

import json

import httpx
import pytest

from llm_gateway.core.llm import (
    AnthropicProvider,
    ChatMessage,
    Delta,
    Done,
    MockProvider,
    OpenAIProvider,
    ProviderError,
    Usage,
    complete,
    estimate_messages_tokens,
    estimate_tokens,
    get_provider,
)

MESSAGES = [
    ChatMessage("system", "Be brief"),
    ChatMessage("user", "Hi"),
]


def sse(*events: str) -> bytes:
    return "".join(f"{e}\n\n" for e in events).encode()


def fake_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def collect(provider, **kw):
    return [
        e
        async for e in provider.stream(
            model=kw.get("model", "m"),
            messages=kw.get("messages", MESSAGES),
            max_tokens=kw.get("max_tokens", 50),
            temperature=kw.get("temperature"),
        )
    ]


# ------------------------------------------------------------------ OpenAI
OPENAI_STREAM = sse(
    'data: {"choices":[{"delta":{"role":"assistant","content":""}}]}',
    'data: {"choices":[{"delta":{"content":"Hel"}}]}',
    'data: {"choices":[{"delta":{"content":"lo"},"finish_reason":"stop"}]}',
    'data: {"choices":[],"usage":{"prompt_tokens":10,"completion_tokens":2,'
    '"prompt_tokens_details":{"cached_tokens":4}}}',
    "data: [DONE]",
)


async def test_openai_stream_parses_text_and_usage():
    seen = {}

    def handler(request: httpx.Request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, content=OPENAI_STREAM)

    events = await collect(OpenAIProvider("sk-test", fake_client(handler)))

    assert [e.text for e in events if isinstance(e, Delta)] == ["Hel", "lo"]
    done = events[-1]
    assert isinstance(done, Done)
    assert done.finish_reason == "stop"
    # OpenAI's prompt_tokens includes cached tokens; we split them out
    assert done.usage == Usage(input_tokens=6, output_tokens=2, cached_tokens=4)

    assert seen["url"].endswith("/chat/completions")
    assert seen["auth"] == "Bearer sk-test"
    assert seen["body"]["stream_options"] == {"include_usage": True}
    assert seen["body"]["max_completion_tokens"] == 50
    assert "temperature" not in seen["body"]
    assert seen["body"]["messages"][0] == {
        "role": "system",
        "content": "Be brief",
    }


async def test_openai_sends_temperature_when_given():
    body = {}

    def handler(request):
        body.update(json.loads(request.content))
        return httpx.Response(200, content=OPENAI_STREAM)

    await collect(OpenAIProvider("k", fake_client(handler)), temperature=0.3)
    assert body["temperature"] == 0.3


async def test_openai_http_error_raises_provider_error():
    def handler(request):
        return httpx.Response(401, json={"error": "bad key"})

    with pytest.raises(ProviderError) as exc:
        await collect(OpenAIProvider("k", fake_client(handler)))
    assert exc.value.status_code == 401
    assert "bad key" in exc.value.message


# --------------------------------------------------------------- Anthropic
ANTHROPIC_STREAM = sse(
    "event: message_start\ndata: "
    + json.dumps(
        {
            "type": "message_start",
            "message": {
                "usage": {
                    "input_tokens": 12,
                    "cache_read_input_tokens": 3,
                    "cache_creation_input_tokens": 5,
                    "output_tokens": 1,
                }
            },
        }
    ),
    "event: content_block_delta\ndata: "
    + json.dumps(
        {
            "type": "content_block_delta",
            "delta": {"type": "text_delta", "text": "Hi "},
        }
    ),
    "event: content_block_delta\ndata: "
    + json.dumps(
        {
            "type": "content_block_delta",
            "delta": {"type": "text_delta", "text": "there"},
        }
    ),
    "event: message_delta\ndata: "
    + json.dumps(
        {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn"},
            "usage": {"output_tokens": 7},
        }
    ),
    'event: message_stop\ndata: {"type":"message_stop"}',
)


async def test_anthropic_stream_parses_text_and_usage():
    seen = {}

    def handler(request: httpx.Request):
        seen["headers"] = request.headers
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, content=ANTHROPIC_STREAM)

    events = await collect(AnthropicProvider("ak", fake_client(handler)))

    assert "".join(e.text for e in events if isinstance(e, Delta)) == (
        "Hi there"
    )
    done = events[-1]
    assert done.finish_reason == "end_turn"
    assert done.usage == Usage(
        input_tokens=12,
        output_tokens=7,
        cached_tokens=3,
        cache_write_tokens=5,
    )
    # System prompt moves to the top-level field
    assert seen["body"]["system"] == "Be brief"
    assert seen["body"]["messages"] == [{"role": "user", "content": "Hi"}]
    assert seen["headers"]["x-api-key"] == "ak"
    assert seen["headers"]["anthropic-version"] == "2023-06-01"


async def test_anthropic_error_event_raises():
    body = sse(
        "event: error\ndata: "
        + json.dumps({"type": "error", "error": {"message": "overloaded"}})
    )

    def handler(request):
        return httpx.Response(200, content=body)

    with pytest.raises(ProviderError, match="overloaded"):
        await collect(AnthropicProvider("k", fake_client(handler)))


# -------------------------------------------------------------- mock/misc
async def test_mock_provider_reports_context_size():
    result = await complete(
        MockProvider(),
        model="mock-1",
        messages=MESSAGES,
        max_tokens=10,
    )
    assert "2 message(s)" in result.text
    assert "You said: Hi" in result.text
    assert result.usage.output_tokens > 0
    assert result.finish_reason == "stop"


async def test_mock_provider_truncates_long_echo():
    result = await complete(
        MockProvider(),
        model="m",
        messages=[ChatMessage("user", "x" * 1000)],
        max_tokens=10,
    )
    assert len(result.text) < 300


def test_get_provider_rejects_unknown_vendor():
    with pytest.raises(ProviderError) as exc:
        get_provider("nope", "k")
    assert exc.value.status_code == 400


@pytest.mark.parametrize("name", ["openai", "OpenAI", "anthropic", "mock"])
def test_get_provider_known_vendors(name):
    assert get_provider(name, "k", httpx.AsyncClient()) is not None


def test_token_estimates():
    assert estimate_tokens("") == 1
    assert estimate_tokens("a" * 400) == 101
    # +4 per message for role/formatting overhead
    assert estimate_messages_tokens(MESSAGES) == (
        estimate_tokens("Be brief") + 4 + estimate_tokens("Hi") + 4
    )
