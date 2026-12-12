"""Provider adapters: SSE parsing, usage normalisation, request shape and
error handling, against fake HTTP servers (httpx.MockTransport)."""

import json

import httpx
import pytest

from llm_gateway.core.llm import (
    AnthropicProvider,
    ChatMessage,
    CohereProvider,
    Delta,
    Done,
    GroqProvider,
    MockProvider,
    NvidiaProvider,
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


@pytest.mark.parametrize(
    "name, cls",
    [
        ("openai", OpenAIProvider),
        ("OpenAI", OpenAIProvider),
        ("anthropic", AnthropicProvider),
        ("nvidia", NvidiaProvider),
        ("groq", GroqProvider),
        ("cohere", CohereProvider),
        ("mock", MockProvider),
    ],
)
def test_get_provider_known_vendors(name, cls):
    assert isinstance(get_provider(name, "k", httpx.AsyncClient()), cls)


def test_token_estimates():
    assert estimate_tokens("") == 1
    assert estimate_tokens("a" * 400) == 101
    # +4 per message for role/formatting overhead
    assert estimate_messages_tokens(MESSAGES) == (
        estimate_tokens("Be brief") + 4 + estimate_tokens("Hi") + 4
    )


# ---------------------------------------------------- Groq (OpenAI-compatible)
def capture(stream: bytes, seen: dict):
    def handler(request: httpx.Request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, content=stream)

    return fake_client(handler)


async def test_groq_uses_its_url_and_reads_x_groq_usage():
    seen: dict = {}
    stream = sse(
        'data: {"choices":[{"delta":{"content":"Hi"},"finish_reason":"stop"}],'
        '"x_groq":{"id":"r1","usage":{"prompt_tokens":9,"completion_tokens":1}}}',
        "data: [DONE]",
    )
    events = await collect(GroqProvider("gsk-test", capture(stream, seen)))

    assert seen["url"] == "https://api.groq.com/openai/v1/chat/completions"
    assert seen["auth"] == "Bearer gsk-test"
    assert seen["body"]["max_completion_tokens"] == 50
    assert seen["body"]["stream_options"] == {"include_usage": True}
    assert events[-1].usage == Usage(input_tokens=9, output_tokens=1)


# --------------------------------------------------- NVIDIA (OpenAI-compatible)
async def test_nvidia_request_shape_and_estimated_usage():
    seen: dict = {}
    stream = sse(
        'data: {"choices":[{"delta":{"content":"Hello there"}}]}',
        'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}',
        "data: [DONE]",
    )
    events = await collect(
        NvidiaProvider("nvapi-test", capture(stream, seen)),
        model="meta/llama-3.3-70b-instruct",
    )

    assert seen["url"] == "https://integrate.api.nvidia.com/v1/chat/completions"
    body = seen["body"]
    assert body["model"] == "meta/llama-3.3-70b-instruct"
    assert body["max_tokens"] == 50
    # NIM's schema rejects unknown fields
    assert "stream_options" not in body
    assert "max_completion_tokens" not in body

    done = events[-1]
    assert done.finish_reason == "stop"
    # No usage in the stream: estimated instead of billed as zero
    assert done.usage == Usage(
        input_tokens=estimate_messages_tokens(MESSAGES),
        output_tokens=estimate_tokens("Hello there"),
    )


async def test_nvidia_uses_real_usage_when_sent():
    stream = sse(
        'data: {"choices":[{"delta":{"content":"Hi"},"finish_reason":"stop"}],'
        '"usage":{"prompt_tokens":12,"completion_tokens":3}}',
        "data: [DONE]",
    )
    events = await collect(NvidiaProvider("k", capture(stream, {})))
    assert events[-1].usage == Usage(input_tokens=12, output_tokens=3)


async def test_openai_compatible_error_chunk_raises():
    stream = sse('data: {"error":{"message":"model overloaded"}}')
    with pytest.raises(ProviderError) as exc:
        await collect(NvidiaProvider("k", capture(stream, {})))
    assert exc.value.status_code == 502
    assert "overloaded" in exc.value.message


# ------------------------------------------------------------------- Cohere
# Shape recorded from the live API (command-a-plus-05-2026, a reasoning
# model): a thinking block, then the text block, then `data: [DONE]`.
COHERE_STREAM = sse(
    'event: message-start\ndata: {"id":"x","type":"message-start","delta":'
    '{"message":{"role":"assistant","content":[],"tool_plan":"",'
    '"tool_calls":[],"citations":[]}}}',
    'event: content-start\ndata: {"type":"content-start","index":0,'
    '"delta":{"message":{"content":{"type":"thinking","thinking":""}}}}',
    'event: content-delta\ndata: {"type":"content-delta","index":0,'
    '"delta":{"message":{"content":{"thinking":"The user wants"}}}}',
    'event: content-end\ndata: {"type":"content-end","index":0}',
    'event: content-start\ndata: {"type":"content-start","index":1,'
    '"delta":{"message":{"content":{"type":"text","text":""}}}}',
    'event: content-delta\ndata: {"type":"content-delta","index":1,'
    '"delta":{"message":{"content":{"text":"Hel"}}}}',
    'event: content-delta\ndata: {"type":"content-delta","index":1,'
    '"delta":{"message":{"content":{"text":"lo"}}}}',
    'event: content-end\ndata: {"type":"content-end","index":1}',
    'event: message-end\ndata: {"type":"message-end","delta":'
    '{"finish_reason":"COMPLETE","usage":{"billed_units":{"input_tokens":5,'
    '"output_tokens":2},"tokens":{"input_tokens":71,"output_tokens":41,'
    '"reasoning_tokens":39},"cached_tokens":0}}}',
    "data: [DONE]",
)


async def test_cohere_stream_parses_text_and_billed_usage():
    seen: dict = {}
    events = await collect(
        CohereProvider("co-test", capture(COHERE_STREAM, seen)), temperature=0.2
    )

    # Thinking is not passed on, only the answer text
    assert [e.text for e in events if isinstance(e, Delta)] == ["Hel", "lo"]
    done = events[-1]
    assert done.finish_reason == "stop"
    # billed_units, not tokens (which includes Cohere's own preamble)
    assert done.usage == Usage(input_tokens=5, output_tokens=2)

    assert seen["url"] == "https://api.cohere.com/v2/chat"
    assert seen["auth"] == "Bearer co-test"
    body = seen["body"]
    assert body["stream"] is True
    assert body["max_tokens"] == 50
    assert body["temperature"] == 0.2
    # v2 accepts the system role inline
    assert body["messages"][0] == {"role": "system", "content": "Be brief"}


async def test_cohere_max_tokens_maps_to_length():
    stream = sse(
        'event: content-delta\ndata: {"type":"content-delta","delta":'
        '{"message":{"content":{"text":"x"}}}}',
        'event: message-end\ndata: {"type":"message-end","delta":'
        '{"finish_reason":"MAX_TOKENS","usage":{"billed_units":'
        '{"input_tokens":1,"output_tokens":1}}}}',
    )
    events = await collect(CohereProvider("k", capture(stream, {})))
    assert events[-1].finish_reason == "length"


async def test_cohere_stream_error_raises():
    stream = sse(
        'event: message-end\ndata: {"type":"message-end","delta":'
        '{"finish_reason":"ERROR","error":"internal failure"}}'
    )
    with pytest.raises(ProviderError) as exc:
        await collect(CohereProvider("k", capture(stream, {})))
    assert exc.value.status_code == 502


async def test_cohere_http_error_raises_provider_error():
    def handler(request):
        return httpx.Response(429, json={"id": "e", "message": "rate limited"})

    with pytest.raises(ProviderError) as exc:
        await collect(CohereProvider("k", fake_client(handler)))
    assert exc.value.status_code == 429


async def test_unreadable_stream_line_is_a_provider_error_not_a_crash(
    client, mock_model, make_key, monkeypatch
):
    """A format surprise from a provider must map to 502, not 500."""
    from conftest import bearer

    async def bad_stream(self, **kwargs):
        json.loads("[DONE")  # what a changed stream format looks like
        yield  # pragma: no cover

    monkeypatch.setattr(MockProvider, "stream", bad_stream)
    raw, _, _ = await make_key()
    r = await client.post(
        "/v1/chat/completions",
        json={
            "model": "mock-1",
            "messages": [{"role": "user", "content": "hi"}],
        },
        headers=bearer(raw),
    )
    assert r.status_code == 502
    assert "Unreadable response from mock" in r.json()["detail"]
