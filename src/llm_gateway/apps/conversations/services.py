import asyncio
import logging
import uuid
from dataclasses import dataclass

from fastapi import HTTPException, status
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from llm_gateway.apps.conversations.models import Conversation, Message
from llm_gateway.apps.tenants.services import AuthContext
from llm_gateway.common.exceptions import ResourceNotFoundException
from llm_gateway.common.helpers import ist_now
from llm_gateway.core import telemetry as tm
from llm_gateway.core.config import get_settings
from llm_gateway.core.db import async_session
from llm_gateway.core.llm import ChatMessage, Usage, estimate_tokens
from llm_gateway.core.redis import get_redis

log = logging.getLogger(__name__)

HISTORY_LOAD_LIMIT = 500

RELEASE_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""


def lock_name(conversation_id: uuid.UUID) -> str:
    return f"conv_lock:{conversation_id}"


async def acquire_lock(conversation_id: uuid.UUID, owner: str) -> None:
    ok = await get_redis().set(
        lock_name(conversation_id),
        owner,
        nx=True,
        ex=get_settings().CONVERSATION_LOCK_TTL,
    )
    if not ok:
        tm.LOCK_CONFLICTS.inc()
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail="Another turn is in progress for this conversation",
        )


async def release_lock(conversation_id: uuid.UUID, owner: str) -> None:
    try:
        await get_redis().eval(
            RELEASE_LUA, 1, lock_name(conversation_id), owner
        )
    except Exception:
        log.exception("failed to release lock for %s", conversation_id)


async def get_owned(
    conversation_id: uuid.UUID, tenant_id: int, session: AsyncSession
) -> Conversation:
    """404 (not 403) for other tenants' ids: don't reveal they exist."""
    conv = await session.get(Conversation, conversation_id)
    if not conv or conv.is_deleted or conv.tenant_id != tenant_id:
        raise ResourceNotFoundException("Conversation", str(conversation_id))
    return conv


@dataclass
class Context:
    messages: list[ChatMessage]
    history_sent: int
    tokens: int
    truncated: bool
    summary_used: bool
    # Tokens of all history after the summary, sent or not
    unsummarized_tokens: int


def _system_message(
    system_prompt: str | None, summary: str | None
) -> ChatMessage | None:
    parts = []
    if system_prompt:
        parts.append(system_prompt)
    if summary:
        parts.append(
            "Summary of the earlier part of this conversation:\n" + summary
        )
    return ChatMessage("system", "\n\n".join(parts)) if parts else None


async def build_context(
    *,
    conv: Conversation | None,
    system_prompt: str | None,
    user_text: str,
    context_window: int,
    max_tokens: int,
    session: AsyncSession,
) -> Context:
    """system (+summary) + as many recent messages as fit + the new one."""
    with tm.tracer.start_as_current_span("conversation.load_history") as span:
        summary = conv.summary if conv else None
        system = _system_message(
            conv.system_prompt if conv else system_prompt, summary
        )
        user = ChatMessage("user", user_text)

        fixed = estimate_tokens(user_text) + 4
        if system:
            fixed += estimate_tokens(system.content) + 4
        budget = (
            context_window
            - max_tokens
            - get_settings().CONTEXT_SAFETY_MARGIN_TOKENS
            - fixed
        )
        if budget < 0:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                detail="Message plus max_tokens exceed the model's context",
            )

        rows: list[Message] = []
        if conv:
            result = await session.exec(
                select(Message)
                .where(
                    Message.conversation_id == conv.id,
                    Message.seq > conv.summary_until_seq,
                )
                .order_by(col(Message.seq).desc())
                .limit(HISTORY_LOAD_LIMIT)
            )
            rows = list(result.all())

        unsummarized = sum(m.tokens + 4 for m in rows)
        picked: list[Message] = []
        used = 0
        for m in rows:  # newest first
            cost = m.tokens + 4
            if used + cost > budget:
                break
            picked.append(m)
            used += cost
        picked.reverse()
        # Providers expect the history to start with a user turn
        while picked and picked[0].role != "user":
            picked.pop(0)

        history = [ChatMessage(m.role, m.content) for m in picked]
        messages = ([system] if system else []) + history + [user]
        ctx = Context(
            messages=messages,
            history_sent=len(history),
            tokens=used + fixed,
            truncated=len(picked) < len(rows),
            summary_used=bool(summary),
            unsummarized_tokens=unsummarized,
        )
        span.set_attributes(
            {
                "conversation.id": str(conv.id) if conv else "new",
                "conversation.turn": (conv.message_count // 2 + 1)
                if conv
                else 1,
                "context.messages_sent": ctx.history_sent,
                "context.tokens": ctx.tokens,
                "context.truncated": ctx.truncated,
                "context.summary_used": ctx.summary_used,
            }
        )
        tm.CONTEXT_TOKENS.observe(ctx.tokens)
        return ctx


async def save_turn(
    *,
    conversation_id: uuid.UUID,
    is_new: bool,
    auth: AuthContext,
    system_prompt: str | None,
    user_text: str,
    assistant_text: str,
    model_name: str,
    usage: Usage,
    request_id: str,
) -> Conversation:
    """Write the user + assistant messages in one transaction. Runs in the
    API (not Celery) so the next turn always sees this one."""
    with tm.tracer.start_as_current_span("conversation.save_turn"):
        async with async_session() as session:
            if is_new:
                conv = Conversation(
                    id=conversation_id,
                    tenant_id=auth.tenant_id,
                    virtual_key_id=auth.key_id,
                    system_prompt=system_prompt,
                )
                session.add(conv)
                await session.flush()
            else:
                result = await session.exec(
                    select(Conversation)
                    .where(Conversation.id == conversation_id)
                    .with_for_update()
                )
                conv = result.one()

            # The provider reports input tokens for the whole prompt
            # (history included), so a user message's own size is estimated.
            user_tokens = estimate_tokens(user_text)
            seq = conv.message_count
            session.add_all(
                [
                    Message(
                        conversation_id=conversation_id,
                        seq=seq + 1,
                        role="user",
                        content=user_text,
                        tokens=user_tokens,
                        request_id=request_id,
                    ),
                    Message(
                        conversation_id=conversation_id,
                        seq=seq + 2,
                        role="assistant",
                        content=assistant_text,
                        model_name=model_name,
                        tokens=usage.output_tokens,
                        request_id=request_id,
                    ),
                ]
            )
            conv.message_count = seq + 2
            conv.total_tokens += user_tokens + usage.output_tokens
            conv.updated_at = ist_now()
            session.add(conv)
            await session.commit()
            await session.refresh(conv)
        tm.CONVERSATION_TURNS.labels(auth.tenant_name, model_name).inc()
        return conv


async def maybe_summarize(
    *,
    conversation_id: uuid.UUID,
    unsummarized_tokens: int,
    context_window: int,
    model_name: str,
) -> None:
    """Queue a background summary once history gets long. Deduplicated so
    only one summary job per conversation runs at a time."""
    settings = get_settings()
    if unsummarized_tokens < settings.SUMMARIZE_THRESHOLD * context_window:
        return
    queued = await get_redis().set(
        f"summarizing:{conversation_id}", "1", nx=True, ex=300
    )
    if not queued:
        return
    from llm_gateway.apps.conversations.tasks import summarize_conversation

    try:
        await asyncio.to_thread(
            summarize_conversation.apply_async,
            args=[str(conversation_id), model_name],
        )
    except Exception:
        log.exception("failed to queue summary for %s", conversation_id)


async def list_conversations(
    *, tenant_id: int, limit: int, offset: int, session: AsyncSession
) -> list[Conversation]:
    result = await session.exec(
        select(Conversation)
        .where(
            Conversation.tenant_id == tenant_id,
            col(Conversation.is_deleted).is_(False),
        )
        .order_by(col(Conversation.updated_at).desc())
        .limit(limit)
        .offset(offset)
    )
    return list(result.all())


async def list_messages(
    *, conversation_id: uuid.UUID, session: AsyncSession
) -> list[Message]:
    result = await session.exec(
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .order_by(col(Message.seq))
    )
    return list(result.all())
