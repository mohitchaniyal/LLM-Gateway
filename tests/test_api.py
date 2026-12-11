"""HTTP-level tests through the real FastAPI app (ASGI, no network):
auth, admin, OpenAI-compatible endpoint, conversations, limits."""

import json
from datetime import UTC, datetime, timedelta

from conftest import ADMIN_HEADERS, bearer

from llm_gateway.apps.conversations.services import lock_name
from llm_gateway.apps.usage.services import spend_key
from llm_gateway.core.llm import MockProvider, ProviderError

COMPLETION = {
    "model": "mock-1",
    "messages": [{"role": "user", "content": "hi"}],
}


def sse_events(text: str) -> list:
    return [
        line[6:] if line[6:] == "[DONE]" else json.loads(line[6:])
        for line in text.splitlines()
        if line.startswith("data: ")
    ]


# --------------------------------------------------------------------- auth
async def test_missing_and_bad_keys_are_401(client, mock_model):
    assert (await client.get("/v1/models")).status_code == 401
    r = await client.get("/v1/models", headers=bearer("vk-nope"))
    assert r.status_code == 401
    r = await client.get("/v1/models", headers=bearer("sk-not-virtual"))
    assert r.status_code == 401


async def test_models_lists_allowed_models(client, mock_model, make_key):
    raw, _, _ = await make_key()
    r = await client.get("/v1/models", headers=bearer(raw))
    assert r.status_code == 200
    assert [m["id"] for m in r.json()["data"]] == ["mock-1"]

    raw2, _, _ = await make_key(allowed_models=["other"])
    r = await client.get("/v1/models", headers=bearer(raw2))
    assert r.json()["data"] == []


async def test_model_not_in_allow_list_is_403(client, mock_model, make_key):
    raw, _, _ = await make_key(allowed_models=["gpt-4o"])
    r = await client.post(
        "/v1/chat/completions", json=COMPLETION, headers=bearer(raw)
    )
    assert r.status_code == 403


async def test_expired_key_is_401(client, mock_model, make_key):
    raw, _, _ = await make_key(
        expires_at=datetime.now(UTC) - timedelta(minutes=1)
    )
    r = await client.get("/v1/models", headers=bearer(raw))
    assert r.status_code == 401
    assert "expired" in r.json()["detail"]


async def test_auth_is_cached_in_redis(client, mock_model, make_key, redis):
    raw, tenant, _ = await make_key()
    await client.get("/v1/models", headers=bearer(raw))
    cached = [k for k in await redis.keys("vk:*")]
    assert len(cached) == 1
    assert json.loads(await redis.get(cached[0]))["tenant_id"] == tenant.id


# -------------------------------------------------------------------- admin
async def test_admin_requires_admin_key(client, engine):
    r = await client.post("/api/v1/admin/tenants", json={"name": "x"})
    assert r.status_code == 401
    r = await client.post(
        "/api/v1/admin/tenants",
        json={"name": "x"},
        headers={"X-Admin-Key": "wrong"},
    )
    assert r.status_code == 401
    r = await client.get("/api/v1/config/vendors")
    assert r.status_code == 401


async def test_admin_key_lifecycle(client, mock_model):
    r = await client.post(
        "/api/v1/admin/tenants", json={"name": "acme"}, headers=ADMIN_HEADERS
    )
    assert r.status_code == 201
    tid = r.json()["id"]
    dup = await client.post(
        "/api/v1/admin/tenants", json={"name": "acme"}, headers=ADMIN_HEADERS
    )
    assert dup.status_code == 409

    r = await client.post(
        f"/api/v1/admin/tenants/{tid}/keys",
        json={"name": "prod", "rpm_limit": 10},
        headers=ADMIN_HEADERS,
    )
    assert r.status_code == 201
    created = r.json()
    raw = created["key"]
    assert raw.startswith(created["key_prefix"])

    listed = await client.get(
        f"/api/v1/admin/tenants/{tid}/keys", headers=ADMIN_HEADERS
    )
    assert "key" not in listed.json()[0]  # shown once, never again
    assert "key_hash" not in listed.json()[0]

    # Works, gets cached, then revocation takes effect immediately
    assert (
        await client.get("/v1/models", headers=bearer(raw))
    ).status_code == 200
    r = await client.delete(
        f"/api/v1/admin/keys/{created['id']}", headers=ADMIN_HEADERS
    )
    assert r.json()["is_active"] is False
    assert (
        await client.get("/v1/models", headers=bearer(raw))
    ).status_code == 401


async def test_deactivating_tenant_blocks_its_keys(
    client, mock_model, make_key
):
    raw, tenant, _ = await make_key()
    assert (
        await client.get("/v1/models", headers=bearer(raw))
    ).status_code == 200
    r = await client.patch(
        f"/api/v1/admin/tenants/{tenant.id}",
        json={"is_active": False},
        headers=ADMIN_HEADERS,
    )
    assert r.status_code == 200
    assert (
        await client.get("/v1/models", headers=bearer(raw))
    ).status_code == 401


async def test_vendor_response_hides_provider_key(client, mock_model):
    r = await client.get("/api/v1/config/vendors", headers=ADMIN_HEADERS)
    assert r.status_code == 200
    assert all("api_key" not in v for v in r.json())


# ------------------------------------------------------- /v1/chat/completions
async def test_chat_completions_openai_format(
    client, mock_model, make_key, published
):
    raw, tenant, vkey = await make_key()
    r = await client.post(
        "/v1/chat/completions", json=COMPLETION, headers=bearer(raw)
    )
    assert r.status_code == 200
    body = r.json()
    assert body["object"] == "chat.completion"
    assert body["choices"][0]["message"]["role"] == "assistant"
    assert "You said: hi" in body["choices"][0]["message"]["content"]
    assert body["usage"]["total_tokens"] > 0
    assert body["id"] == f"chatcmpl-{r.headers['x-request-id']}"

    # One usage event handed to Celery, with cost from model pricing
    [event] = published["logs"]
    assert event["tenant_id"] == tenant.id
    assert event["virtual_key_id"] == vkey.id
    assert event["status"] == "success"
    assert event["request_id"] == r.headers["x-request-id"]
    assert float(event["cost_usd"]) > 0


async def test_chat_completions_streaming(client, mock_model, make_key):
    raw, _, _ = await make_key()
    r = await client.post(
        "/v1/chat/completions",
        json={**COMPLETION, "stream": True},
        headers=bearer(raw),
    )
    assert r.headers["content-type"].startswith("text/event-stream")
    events = sse_events(r.text)
    assert events[-1] == "[DONE]"
    chunks = events[:-1]
    assert all(c["object"] == "chat.completion.chunk" for c in chunks)
    text = "".join(c["choices"][0]["delta"].get("content", "") for c in chunks)
    assert "You said: hi" in text
    assert chunks[-1]["choices"][0]["finish_reason"] == "stop"
    assert chunks[-1]["usage"]["completion_tokens"] > 0


async def test_unknown_model_is_404(client, mock_model, make_key):
    raw, _, _ = await make_key()
    r = await client.post(
        "/v1/chat/completions",
        json={**COMPLETION, "model": "nope"},
        headers=bearer(raw),
    )
    assert r.status_code == 404


async def test_rpm_limit_returns_429(client, mock_model, make_key):
    raw, _, _ = await make_key(rpm_limit=2)
    codes = [
        (
            await client.post(
                "/v1/chat/completions", json=COMPLETION, headers=bearer(raw)
            )
        ).status_code
        for _ in range(3)
    ]
    assert codes == [200, 200, 429]


async def test_budget_exhausted_returns_402(
    client, mock_model, make_key, redis
):
    raw, tenant, _ = await make_key(budget=1)
    await redis.set(spend_key(tenant.id), 1.0)
    r = await client.post(
        "/v1/chat/completions", json=COMPLETION, headers=bearer(raw)
    )
    assert r.status_code == 402


async def test_spend_counter_increases(client, mock_model, make_key, redis):
    raw, tenant, _ = await make_key(budget=100)
    await client.post(
        "/v1/chat/completions", json=COMPLETION, headers=bearer(raw)
    )
    assert float(await redis.get(spend_key(tenant.id))) > 0


async def test_upstream_error_maps_to_502_and_is_logged(
    client, mock_model, make_key, published, monkeypatch
):
    async def failing_stream(self, **kwargs):
        raise ProviderError(500, "provider down")
        yield  # pragma: no cover

    monkeypatch.setattr(MockProvider, "stream", failing_stream)
    raw, _, _ = await make_key()
    r = await client.post(
        "/v1/chat/completions", json=COMPLETION, headers=bearer(raw)
    )
    assert r.status_code == 502
    assert "provider down" in r.json()["detail"]
    assert published["logs"][0]["status"] == "error"


# ---------------------------------------------------------------- /v1/chat
async def test_conversation_keeps_history(client, mock_model, make_key):
    raw, _, _ = await make_key()
    h = bearer(raw)
    r1 = await client.post(
        "/v1/chat",
        json={
            "model": "mock-1",
            "message": "My name is Sam",
            "system": "Be brief",
        },
        headers=h,
    )
    assert r1.status_code == 200
    cid = r1.json()["conversation_id"]
    assert r1.headers["x-conversation-id"] == cid
    assert r1.json()["context"]["messages_sent"] == 0

    r2 = await client.post(
        "/v1/chat",
        json={
            "model": "mock-1",
            "conversation_id": cid,
            "message": "What's my name?",
        },
        headers=h,
    )
    body = r2.json()
    assert body["conversation_id"] == cid
    assert body["context"]["messages_sent"] == 2
    # system + 2 history + new message reached the model
    assert "4 message(s)" in body["message"]["content"]

    msgs = (
        await client.get(f"/v1/conversations/{cid}/messages", headers=h)
    ).json()
    assert [(m["seq"], m["role"]) for m in msgs] == [
        (1, "user"),
        (2, "assistant"),
        (3, "user"),
        (4, "assistant"),
    ]
    conv = (await client.get(f"/v1/conversations/{cid}", headers=h)).json()
    assert conv["system_prompt"] == "Be brief"
    assert conv["message_count"] == 4


async def test_streaming_turn_is_saved(client, mock_model, make_key):
    raw, _, _ = await make_key()
    r = await client.post(
        "/v1/chat",
        json={"model": "mock-1", "message": "hi", "stream": True},
        headers=bearer(raw),
    )
    events = sse_events(r.text)
    assert events[0]["type"] == "start"
    assert events[-1]["type"] == "done"
    assert {e["type"] for e in events[1:-1]} == {"delta"}
    cid = events[0]["conversation_id"]

    msgs = (
        await client.get(
            f"/v1/conversations/{cid}/messages", headers=bearer(raw)
        )
    ).json()
    text = "".join(e["text"] for e in events if e["type"] == "delta")
    assert msgs[1]["content"] == text


async def test_other_tenant_cannot_see_or_continue(
    client, mock_model, make_key
):
    raw1, _, _ = await make_key()
    raw2, _, _ = await make_key()
    cid = (
        await client.post(
            "/v1/chat",
            json={"model": "mock-1", "message": "secret"},
            headers=bearer(raw1),
        )
    ).json()["conversation_id"]

    for method, url, body in (
        ("GET", f"/v1/conversations/{cid}", None),
        ("GET", f"/v1/conversations/{cid}/messages", None),
        ("DELETE", f"/v1/conversations/{cid}", None),
        (
            "POST",
            "/v1/chat",
            {"model": "mock-1", "conversation_id": cid, "message": "x"},
        ),
    ):
        r = await client.request(method, url, json=body, headers=bearer(raw2))
        assert r.status_code == 404, (method, url)


async def test_concurrent_turn_gets_409(client, mock_model, make_key, redis):
    raw, _, _ = await make_key()
    h = bearer(raw)
    cid = (
        await client.post(
            "/v1/chat", json={"model": "mock-1", "message": "a"}, headers=h
        )
    ).json()["conversation_id"]

    await redis.set(lock_name(cid), "another-request")
    r = await client.post(
        "/v1/chat",
        json={"model": "mock-1", "conversation_id": cid, "message": "b"},
        headers=h,
    )
    assert r.status_code == 409


async def test_lock_released_after_turn(client, mock_model, make_key, redis):
    raw, _, _ = await make_key()
    h = bearer(raw)
    cid = (
        await client.post(
            "/v1/chat", json={"model": "mock-1", "message": "a"}, headers=h
        )
    ).json()["conversation_id"]
    for stream in (False, True):
        r = await client.post(
            "/v1/chat",
            json={
                "model": "mock-1",
                "conversation_id": cid,
                "message": "b",
                "stream": stream,
            },
            headers=h,
        )
        assert r.status_code == 200
        assert await redis.get(lock_name(cid)) is None


async def test_failed_turn_saves_nothing(
    client, mock_model, make_key, redis, monkeypatch
):
    raw, _, _ = await make_key()
    h = bearer(raw)
    cid = (
        await client.post(
            "/v1/chat", json={"model": "mock-1", "message": "a"}, headers=h
        )
    ).json()["conversation_id"]

    async def failing_stream(self, **kwargs):
        raise ProviderError(503, "overloaded")
        yield  # pragma: no cover

    monkeypatch.setattr(MockProvider, "stream", failing_stream)
    r = await client.post(
        "/v1/chat",
        json={"model": "mock-1", "conversation_id": cid, "message": "b"},
        headers=h,
    )
    assert r.status_code == 502
    msgs = (
        await client.get(f"/v1/conversations/{cid}/messages", headers=h)
    ).json()
    assert len(msgs) == 2  # only the first turn
    assert await redis.get(lock_name(cid)) is None  # retry is possible


async def test_failed_first_turn_creates_no_conversation(
    client, mock_model, make_key, monkeypatch
):
    async def failing_stream(self, **kwargs):
        raise ProviderError(500, "down")
        yield  # pragma: no cover

    monkeypatch.setattr(MockProvider, "stream", failing_stream)
    raw, _, _ = await make_key()
    r = await client.post(
        "/v1/chat",
        json={"model": "mock-1", "message": "a"},
        headers=bearer(raw),
    )
    assert r.status_code == 502
    r = await client.get("/v1/conversations", headers=bearer(raw))
    assert r.json() == []


async def test_usage_event_links_conversation(
    client, mock_model, make_key, published
):
    raw, _, _ = await make_key()
    cid = (
        await client.post(
            "/v1/chat",
            json={"model": "mock-1", "message": "a"},
            headers=bearer(raw),
        )
    ).json()["conversation_id"]
    assert published["logs"][-1]["conversation_id"] == cid


async def test_list_and_delete_conversations(client, mock_model, make_key):
    raw, _, _ = await make_key()
    h = bearer(raw)
    ids = [
        (
            await client.post(
                "/v1/chat",
                json={"model": "mock-1", "message": str(i)},
                headers=h,
            )
        ).json()["conversation_id"]
        for i in range(3)
    ]
    listed = (await client.get("/v1/conversations", headers=h)).json()
    assert {c["id"] for c in listed} == set(ids)

    r = await client.delete(f"/v1/conversations/{ids[0]}", headers=h)
    assert r.status_code == 204
    assert (
        await client.get(f"/v1/conversations/{ids[0]}", headers=h)
    ).status_code == 404
    listed = (await client.get("/v1/conversations", headers=h)).json()
    assert len(listed) == 2


async def test_admin_can_read_tenant_conversations(
    client, mock_model, make_key
):
    raw, tenant, _ = await make_key()
    cid = (
        await client.post(
            "/v1/chat",
            json={"model": "mock-1", "message": "a"},
            headers=bearer(raw),
        )
    ).json()["conversation_id"]
    r = await client.get(
        f"/api/v1/admin/tenants/{tenant.id}/conversations",
        headers=ADMIN_HEADERS,
    )
    assert [c["id"] for c in r.json()] == [cid]
    r = await client.get(
        f"/api/v1/admin/conversations/{cid}/messages", headers=ADMIN_HEADERS
    )
    assert len(r.json()) == 2
