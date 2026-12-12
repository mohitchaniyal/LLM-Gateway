"""No database connection may be held while the provider is generating.
Holding one capped each API process at 15 concurrent requests (the pool
size), which a load test showed as a hard ceiling of ~115 req/s."""

import pytest
from conftest import bearer

import llm_gateway.core.db as db
from llm_gateway.core.llm import MockProvider

original_stream = MockProvider.stream


@pytest.fixture
def held_during_call(monkeypatch):
    """Records, for each provider call, how many app sessions still had
    an open transaction (= a checked-out connection) at that moment."""
    sessions = []
    real_factory = db.async_session

    def tracking_factory():
        session = real_factory()
        sessions.append(session)
        return session

    monkeypatch.setattr(db, "async_session", tracking_factory)
    seen: list[int] = []

    async def stream(self, **kw):
        seen.append(sum(s.in_transaction() for s in sessions))
        async for event in original_stream(self, **kw):
            yield event

    monkeypatch.setattr(MockProvider, "stream", stream)
    return seen


@pytest.mark.parametrize("stream", [False, True])
async def test_chat_completions_holds_no_connection(
    client, mock_model, make_key, held_during_call, stream
):
    raw, _, _ = await make_key()
    r = await client.post(
        "/v1/chat/completions",
        json={
            "model": "mock-1",
            "messages": [{"role": "user", "content": "hi"}],
            "stream": stream,
        },
        headers=bearer(raw),
    )
    assert r.status_code == 200
    assert held_during_call == [0]


@pytest.mark.parametrize("stream", [False, True])
async def test_conversation_turns_hold_no_connection(
    client, mock_model, make_key, held_during_call, stream
):
    raw, _, _ = await make_key()
    h = bearer(raw)
    first = await client.post(
        "/v1/chat", json={"model": "mock-1", "message": "hi"}, headers=h
    )
    cid = first.json()["conversation_id"]
    # Second turn loads history and the conversation from the database
    r = await client.post(
        "/v1/chat",
        json={
            "model": "mock-1",
            "message": "again",
            "conversation_id": cid,
            "stream": stream,
        },
        headers=h,
    )
    assert r.status_code == 200
    assert held_during_call == [0, 0]
