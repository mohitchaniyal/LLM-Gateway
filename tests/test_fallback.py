"""fallback_model: when the gateway switches models, when it must not,
and what gets logged, billed and saved."""

from decimal import Decimal

import httpx
import pytest
from conftest import bearer

from llm_gateway.apps.config.models import VendorModel
from llm_gateway.core.llm import Delta, MockProvider, ProviderError

original_stream = MockProvider.stream


@pytest.fixture
async def fallback_model(session, mock_model) -> VendorModel:
    model = VendorModel(
        name="mock-2",
        vendor_id=mock_model.vendor_id,
        tier_id=mock_model.tier_id,
        price_per_m_input_tokens=Decimal("3"),
        price_per_m_output_tokens=Decimal("6"),
        price_per_m_cached_tokens=Decimal("0"),
        price_per_m_cache_writes_tokens=Decimal("0"),
        context_window=4000,
        is_active=True,
    )
    session.add(model)
    await session.commit()
    return model


@pytest.fixture
def primary_fails(monkeypatch):
    """Make mock-1 fail with the given error; other models still work.
    after_text: emit some output before failing (a mid-stream failure)."""

    def _set(exc: BaseException, after_text: str | None = None):
        async def stream(self, *, model, **kw):
            if model == "mock-1":
                if after_text:
                    yield Delta(after_text)
                raise exc
            async for event in original_stream(self, model=model, **kw):
                yield event

        monkeypatch.setattr(MockProvider, "stream", stream)

    return _set


def body(**extra) -> dict:
    return {
        "model": "mock-1",
        "fallback_model": "mock-2",
        "messages": [{"role": "user", "content": "hi"}],
        **extra,
    }


def sse_data(text: str) -> list[str]:
    return [line[6:] for line in text.splitlines() if line.startswith("data: ")]


# ------------------------------------------------- /v1/chat/completions
@pytest.mark.parametrize("status", [401, 403, 404, 429, 500, 503])
async def test_falls_back_on_upstream_failure(
    client, fallback_model, make_key, published, primary_fails, status
):
    primary_fails(ProviderError(status, "boom"))
    raw, _, _ = await make_key()
    r = await client.post(
        "/v1/chat/completions", json=body(), headers=bearer(raw)
    )

    assert r.status_code == 200
    assert r.json()["model"] == "mock-2"
    assert "[mock:mock-2]" in r.json()["choices"][0]["message"]["content"]
    assert r.headers["x-model"] == "mock-2"
    assert r.headers["x-fallback-from"] == "mock-1"

    # Both attempts are logged; ids stay unique
    rid = r.headers["x-request-id"]
    failed, answered = published["logs"]
    assert (failed["request_id"], failed["model_name"]) == (rid, "mock-1")
    assert failed["status"] == "error"
    assert Decimal(failed["cost_usd"]) == 0
    assert (answered["request_id"], answered["model_name"]) == (
        f"{rid}-fallback",
        "mock-2",
    )
    assert answered["status"] == "success"


@pytest.mark.parametrize("status", [400, 413, 422])
async def test_no_fallback_when_the_request_itself_is_bad(
    client, fallback_model, make_key, published, primary_fails, status
):
    primary_fails(ProviderError(status, "bad request"))
    raw, _, _ = await make_key()
    r = await client.post(
        "/v1/chat/completions", json=body(), headers=bearer(raw)
    )

    assert r.status_code == status
    assert len(published["logs"]) == 1


async def test_without_fallback_model_errors_pass_through(
    client, fallback_model, make_key, primary_fails
):
    primary_fails(ProviderError(503, "down"))
    raw, _, _ = await make_key()
    payload = body()
    del payload["fallback_model"]
    r = await client.post(
        "/v1/chat/completions", json=payload, headers=bearer(raw)
    )
    assert r.status_code == 502
    assert "x-fallback-from" not in r.headers


async def test_timeout_falls_back(
    client, fallback_model, make_key, primary_fails
):
    primary_fails(httpx.ReadTimeout("slow"))
    raw, _, _ = await make_key()
    r = await client.post(
        "/v1/chat/completions", json=body(), headers=bearer(raw)
    )
    assert r.status_code == 200
    assert r.headers["x-fallback-from"] == "mock-1"


async def test_timeout_without_fallback_is_502_not_500(
    client, mock_model, make_key, primary_fails
):
    primary_fails(httpx.ConnectError("refused"))
    raw, _, _ = await make_key()
    payload = body()
    del payload["fallback_model"]
    r = await client.post(
        "/v1/chat/completions", json=payload, headers=bearer(raw)
    )
    assert r.status_code == 502
    assert "ConnectError" in r.json()["detail"]


async def test_non_streaming_falls_back_even_after_partial_output(
    client, fallback_model, make_key, primary_fails
):
    # Nothing reached the client yet, so switching is still safe
    primary_fails(ProviderError(500, "died mid-answer"), after_text="partial ")
    raw, _, _ = await make_key()
    r = await client.post(
        "/v1/chat/completions", json=body(), headers=bearer(raw)
    )
    assert r.status_code == 200
    text = r.json()["choices"][0]["message"]["content"]
    assert "partial" not in text and "[mock:mock-2]" in text


async def test_streaming_falls_back_before_first_token(
    client, fallback_model, make_key, primary_fails
):
    primary_fails(ProviderError(429, "slow down"))
    raw, _, _ = await make_key()
    r = await client.post(
        "/v1/chat/completions", json=body(stream=True), headers=bearer(raw)
    )
    assert r.status_code == 200
    assert r.headers["x-fallback-from"] == "mock-1"
    assert '"model": "mock-2"' in sse_data(r.text)[0]


async def test_streaming_never_falls_back_after_output_was_sent(
    client, fallback_model, make_key, published, primary_fails
):
    primary_fails(ProviderError(500, "died mid-stream"), after_text="Hel")
    raw, _, _ = await make_key()
    r = await client.post(
        "/v1/chat/completions", json=body(stream=True), headers=bearer(raw)
    )
    data = sse_data(r.text)
    assert any('"Hel"' in d for d in data)
    assert any("upstream_error" in d for d in data)
    assert "x-fallback-from" not in r.headers
    assert [e["model_name"] for e in published["logs"]] == ["mock-1"]


# ------------------------------------------------------------- validation
async def test_fallback_must_be_allowed_for_the_key(
    client, fallback_model, make_key
):
    raw, _, _ = await make_key(allowed_models=["mock-1"])
    r = await client.post(
        "/v1/chat/completions", json=body(), headers=bearer(raw)
    )
    assert r.status_code == 403
    assert "mock-2" in r.json()["detail"]


async def test_unknown_fallback_is_404_up_front(client, mock_model, make_key):
    raw, _, _ = await make_key()
    r = await client.post(
        "/v1/chat/completions",
        json=body(fallback_model="nope"),
        headers=bearer(raw),
    )
    assert r.status_code == 404


async def test_fallback_equal_to_model_is_422(client, mock_model, make_key):
    raw, _, _ = await make_key()
    r = await client.post(
        "/v1/chat/completions",
        json=body(fallback_model="mock-1"),
        headers=bearer(raw),
    )
    assert r.status_code == 422


# ---------------------------------------------------------------- /v1/chat
async def test_conversation_turn_falls_back_and_saves_the_real_model(
    client, fallback_model, make_key, primary_fails
):
    primary_fails(ProviderError(503, "down"))
    raw, _, _ = await make_key()
    h = bearer(raw)
    r = await client.post(
        "/v1/chat",
        json={"model": "mock-1", "fallback_model": "mock-2", "message": "hi"},
        headers=h,
    )
    assert r.status_code == 200
    data = r.json()
    assert data["model"] == "mock-2"
    assert data["fallback_from"] == "mock-1"
    # Billed at the fallback's prices (3/6 per M), not the primary's (1/2)
    u = data["usage"]
    expected = (u["input_tokens"] * 3 + u["output_tokens"] * 6) / 1_000_000
    assert u["cost_usd"] == pytest.approx(expected)

    messages = (
        await client.get(
            f"/v1/conversations/{data['conversation_id']}/messages", headers=h
        )
    ).json()
    assert messages[-1]["role"] == "assistant"
    assert messages[-1]["model_name"] == "mock-2"


async def test_conversation_stream_start_event_names_the_model(
    client, fallback_model, make_key, primary_fails
):
    primary_fails(ProviderError(500, "down"))
    raw, _, _ = await make_key()
    r = await client.post(
        "/v1/chat",
        json={
            "model": "mock-1",
            "fallback_model": "mock-2",
            "message": "hi",
            "stream": True,
        },
        headers=bearer(raw),
    )
    start = sse_data(r.text)[0]
    assert '"model": "mock-2"' in start
    assert '"fallback_from": "mock-1"' in start


async def test_context_is_planned_for_the_smaller_window(
    client, fallback_model, make_key
):
    # mock-1 has 8000 tokens, mock-2 4000: a message that fits 8000 but
    # not 4000 is refused up front, since either model may answer.
    raw, _, _ = await make_key()
    big = "x" * 4 * 3000  # ~3000 tokens + 1024 max_tokens + 512 margin
    payload = {"model": "mock-1", "message": big}
    assert (
        await client.post("/v1/chat", json=payload, headers=bearer(raw))
    ).status_code == 200
    payload["fallback_model"] = "mock-2"
    r = await client.post("/v1/chat", json=payload, headers=bearer(raw))
    assert r.status_code == 400
