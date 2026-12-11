"""Conversation history: context building and truncation, summaries,
saving turns, and when summaries get queued. Uses in-memory SQLite."""

import uuid

import pytest
from fastapi import HTTPException
from sqlmodel import col, select

from llm_gateway.apps.conversations import services
from llm_gateway.apps.conversations.models import Conversation, Message
from llm_gateway.apps.tenants.services import AuthContext
from llm_gateway.core.config import get_settings
from llm_gateway.core.llm import Usage, estimate_tokens

MARGIN = get_settings().CONTEXT_SAFETY_MARGIN_TOKENS


def auth(tenant_id=1, key_id=1) -> AuthContext:
    return AuthContext(
        key_id=key_id,
        key_prefix="vk-abcde",
        tenant_id=tenant_id,
        tenant_name="acme",
        allowed_models=None,
        rpm_limit=None,
        tpm_limit=None,
        monthly_budget_usd=None,
        expires_at=None,
    )


async def make_conversation(session, turns, **fields) -> Conversation:
    """turns: list of (role, content, tokens)"""
    conv = Conversation(tenant_id=1, virtual_key_id=1, **fields)
    session.add(conv)
    await session.flush()
    for seq, (role, content, tokens) in enumerate(turns, start=1):
        session.add(
            Message(
                conversation_id=conv.id,
                seq=seq,
                role=role,
                content=content,
                tokens=tokens,
            )
        )
    conv.message_count = len(turns)
    await session.commit()
    return conv


async def build(
    session, conv, *, window=8000, max_tokens=100, text="q", system=None
):
    return await services.build_context(
        conv=conv,
        system_prompt=system,
        user_text=text,
        context_window=window,
        max_tokens=max_tokens,
        session=session,
    )


# ------------------------------------------------------------ build_context
async def test_new_conversation_is_system_plus_message(session):
    ctx = await build(session, None, system="Be brief", text="Hello")
    assert [(m.role, m.content) for m in ctx.messages] == [
        ("system", "Be brief"),
        ("user", "Hello"),
    ]
    assert ctx.history_sent == 0
    assert not ctx.truncated and not ctx.summary_used


async def test_history_is_sent_in_order(session):
    conv = await make_conversation(
        session,
        [
            ("user", "u1", 5),
            ("assistant", "a1", 5),
            ("user", "u2", 5),
            ("assistant", "a2", 5),
        ],
        system_prompt="sys",
    )
    ctx = await build(session, conv, text="u3")
    assert [m.content for m in ctx.messages] == [
        "sys",
        "u1",
        "a1",
        "u2",
        "a2",
        "u3",
    ]
    assert ctx.history_sent == 4
    assert ctx.unsummarized_tokens == 4 * (5 + 4)


async def test_stored_system_prompt_wins_over_request(session):
    conv = await make_conversation(session, [], system_prompt="stored")
    ctx = await build(session, conv, system="ignored on later turns")
    assert ctx.messages[0].content == "stored"


async def test_truncation_keeps_newest_messages(session):
    conv = await make_conversation(
        session,
        [
            ("user", "old", 200),
            ("assistant", "old-a", 200),
            ("user", "new", 50),
            ("assistant", "new-a", 50),
        ],
    )
    fixed = estimate_tokens("q") + 4
    # room for the two newest messages (54 + 54) but not a 204-token one
    window = 100 + MARGIN + fixed + 150
    ctx = await build(session, conv, window=window)
    assert [m.content for m in ctx.messages] == ["new", "new-a", "q"]
    assert ctx.truncated


async def test_truncation_never_starts_history_with_assistant(session):
    conv = await make_conversation(
        session,
        [
            ("user", "u1", 100),
            ("assistant", "a1", 10),
            ("user", "u2", 100),
            ("assistant", "a2", 10),
        ],
    )
    fixed = estimate_tokens("q") + 4
    # fits a2 (14) + u2 (104) + a1 (14) = 132, not u1
    window = 100 + MARGIN + fixed + 140
    ctx = await build(session, conv, window=window)
    assert [m.content for m in ctx.messages] == ["u2", "a2", "q"]


async def test_summary_replaces_folded_messages(session):
    conv = await make_conversation(
        session,
        [
            ("user", "u1", 5),
            ("assistant", "a1", 5),
            ("user", "u2", 5),
            ("assistant", "a2", 5),
        ],
        system_prompt="sys",
        summary="User is planning a trip to Japan.",
        summary_until_seq=2,
    )
    ctx = await build(session, conv)
    system = ctx.messages[0]
    assert system.role == "system"
    assert system.content.startswith("sys")
    assert "planning a trip to Japan" in system.content
    assert [m.content for m in ctx.messages[1:]] == ["u2", "a2", "q"]
    assert ctx.summary_used
    assert ctx.unsummarized_tokens == 2 * 9


async def test_message_too_large_for_model_is_rejected(session):
    with pytest.raises(HTTPException) as exc:
        await build(session, None, window=1000, max_tokens=900, text="hi")
    assert exc.value.status_code == 400


# --------------------------------------------------------------- get_owned
async def test_get_owned_hides_other_tenants(session):
    conv = await make_conversation(session, [])
    assert (await services.get_owned(conv.id, 1, session)).id == conv.id
    for tenant_id, cid in ((2, conv.id), (1, uuid.uuid4())):
        with pytest.raises(HTTPException) as exc:
            await services.get_owned(cid, tenant_id, session)
        assert exc.value.status_code == 404


async def test_get_owned_hides_deleted(session):
    conv = await make_conversation(session, [], is_deleted=True)
    with pytest.raises(HTTPException):
        await services.get_owned(conv.id, 1, session)


# --------------------------------------------------------------- save_turn
async def test_save_turn_creates_then_appends(session):
    cid = uuid.uuid4()
    kwargs = dict(
        conversation_id=cid,
        auth=auth(),
        system_prompt="sys",
        model_name="mock-1",
        request_id="r1",
    )
    conv = await services.save_turn(
        **kwargs,
        is_new=True,
        user_text="hi",
        assistant_text="hello",
        usage=Usage(input_tokens=10, output_tokens=3),
    )
    assert conv.message_count == 2
    assert conv.system_prompt == "sys"

    conv = await services.save_turn(
        **kwargs,
        is_new=False,
        user_text="more",
        assistant_text="sure",
        usage=Usage(input_tokens=20, output_tokens=4),
    )
    assert conv.message_count == 4
    assert conv.total_tokens == (
        estimate_tokens("hi") + 3 + estimate_tokens("more") + 4
    )

    rows = (
        await session.exec(
            select(Message)
            .where(Message.conversation_id == cid)
            .order_by(col(Message.seq))
        )
    ).all()
    assert [(m.seq, m.role, m.content) for m in rows] == [
        (1, "user", "hi"),
        (2, "assistant", "hello"),
        (3, "user", "more"),
        (4, "assistant", "sure"),
    ]
    assert rows[1].tokens == 3 and rows[1].model_name == "mock-1"


# ---------------------------------------------------------- maybe_summarize
async def test_summary_not_queued_below_threshold(redis, published):
    await services.maybe_summarize(
        conversation_id=uuid.uuid4(),
        unsummarized_tokens=1000,
        context_window=8000,
        model_name="m",
    )
    assert published["summaries"] == []


async def test_summary_queued_once_above_threshold(redis, published):
    cid = uuid.uuid4()
    for _ in range(3):
        await services.maybe_summarize(
            conversation_id=cid,
            unsummarized_tokens=5000,  # > 0.6 * 8000
            context_window=8000,
            model_name="mock-1",
        )
    assert published["summaries"] == [[str(cid), "mock-1"]]
