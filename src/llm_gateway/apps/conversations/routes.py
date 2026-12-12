import json
import uuid

import anyio
from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse, StreamingResponse

from llm_gateway.apps.conversations import services
from llm_gateway.apps.conversations.models import Conversation
from llm_gateway.apps.conversations.schemas import (
    AssistantMessage,
    ChatRequest,
    ChatResponse,
    ContextInfo,
    ConversationOut,
    MessageOut,
    TurnUsage,
)
from llm_gateway.apps.inference.services import (
    GatewayCall,
    fallback_headers,
    prime_stream,
)
from llm_gateway.apps.tenants.dependencies import AdminDep, AuthDep
from llm_gateway.apps.usage.services import compute_cost
from llm_gateway.common.exceptions import ResourceNotFoundException
from llm_gateway.core.config import get_settings
from llm_gateway.core.db import release_connection
from llm_gateway.core.dependencies import AsyncSessionDep
from llm_gateway.core.llm import Delta, Done, Usage, estimate_tokens

conversations_router = APIRouter(prefix="/v1", tags=["conversations"])
admin_conversations_router = APIRouter(
    prefix="/admin", tags=["admin: conversations"], dependencies=[AdminDep]
)


def _sse(data: dict) -> str:
    return f"data: {json.dumps(data, default=str)}\n\n"


def _turn_usage(call: GatewayCall, usage: Usage) -> TurnUsage:
    return TurnUsage(
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cached_tokens=usage.cached_tokens,
        cost_usd=float(compute_cost(call.model, usage)),
    )


@conversations_router.post("/chat", response_model=ChatResponse)
async def chat(payload: ChatRequest, auth: AuthDep, session: AsyncSessionDep):
    """One conversation turn. Omit `conversation_id` to start a new
    conversation; send the returned id with the next message to continue
    it. The gateway loads the history and sends it to the model."""
    settings = get_settings()
    call = await GatewayCall.prepare(
        auth=auth,
        model_name=payload.model,
        session=session,
        fallback_model_name=payload.fallback_model,
    )
    max_tokens = payload.max_tokens or settings.DEFAULT_MAX_TOKENS
    is_new = payload.conversation_id is None
    cid = payload.conversation_id or uuid.uuid4()
    call.conversation_id = str(cid)

    conv: Conversation | None = None
    lock_held = False
    handed_to_stream = False
    if not is_new:
        conv = await services.get_owned(cid, auth.tenant_id, session)
        await services.acquire_lock(cid, call.request_id)
        lock_held = True

    try:
        ctx = await services.build_context(
            conv=conv,
            system_prompt=payload.system,
            user_text=payload.message,
            # Smaller of model and fallback: either may end up answering
            context_window=call.context_window,
            max_tokens=max_tokens,
            session=session,
        )
        # All database reads are done (saving the turn uses its own
        # session): don't hold a connection during the LLM call.
        await release_connection(session)
        await call.reserve(ctx.messages, max_tokens)
        context_info = ContextInfo(
            messages_sent=ctx.history_sent,
            tokens=ctx.tokens,
            truncated=ctx.truncated,
            summary_used=ctx.summary_used,
        )
        headers = {
            "X-Request-Id": call.request_id,
            "X-Conversation-Id": str(cid),
        }

        async def finish_turn(text: str, usage: Usage) -> None:
            await services.save_turn(
                conversation_id=cid,
                is_new=is_new,
                auth=auth,
                system_prompt=payload.system,
                user_text=payload.message,
                assistant_text=text,
                model_name=call.model.name,
                usage=usage,
                request_id=call.request_id,
            )
            await services.maybe_summarize(
                conversation_id=cid,
                unsummarized_tokens=ctx.unsummarized_tokens
                + estimate_tokens(payload.message)
                + usage.output_tokens,
                context_window=call.model.context_window,
                model_name=call.model.name,
            )

        if not payload.stream:
            result = await call.complete(
                ctx.messages,
                max_tokens=max_tokens,
                temperature=payload.temperature,
            )
            await finish_turn(result.text, result.usage)
            body = ChatResponse(
                conversation_id=cid,
                request_id=call.request_id,
                model=call.model.name,
                message=AssistantMessage(content=result.text),
                finish_reason=result.finish_reason,
                usage=_turn_usage(call, result.usage),
                context=context_info,
                fallback_from=call.fallback_from,
            )
            return JSONResponse(
                body.model_dump(mode="json"),
                headers=headers | fallback_headers(call),
            )

        events = await prime_stream(
            call.stream(
                ctx.messages,
                max_tokens=max_tokens,
                temperature=payload.temperature,
            )
        )

        async def sse():
            parts: list[str] = []
            done = Done()
            try:
                yield _sse(
                    {
                        "type": "start",
                        "conversation_id": str(cid),
                        "request_id": call.request_id,
                        "model": call.model.name,
                        "fallback_from": call.fallback_from,
                        "context": context_info.model_dump(),
                    }
                )
                async for event in events:
                    if isinstance(event, Delta):
                        parts.append(event.text)
                        yield _sse({"type": "delta", "text": event.text})
                    else:
                        done = event
                await finish_turn("".join(parts), done.usage)
                yield _sse(
                    {
                        "type": "done",
                        "finish_reason": done.finish_reason,
                        "usage": _turn_usage(call, done.usage).model_dump(),
                    }
                )
            except Exception as exc:
                # Nothing was saved: the client can retry the same message.
                yield _sse({"type": "error", "message": str(exc)})
            finally:
                if lock_held:
                    with anyio.CancelScope(shield=True):
                        await services.release_lock(cid, call.request_id)

        handed_to_stream = True
        return StreamingResponse(
            sse(),
            media_type="text/event-stream",
            headers=headers | fallback_headers(call),
        )
    finally:
        if lock_held and not handed_to_stream:
            await services.release_lock(cid, call.request_id)


@conversations_router.get(
    "/conversations", response_model=list[ConversationOut]
)
async def list_conversations(
    auth: AuthDep,
    session: AsyncSessionDep,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):
    return await services.list_conversations(
        tenant_id=auth.tenant_id, limit=limit, offset=offset, session=session
    )


@conversations_router.get(
    "/conversations/{conversation_id}", response_model=ConversationOut
)
async def get_conversation(
    conversation_id: uuid.UUID, auth: AuthDep, session: AsyncSessionDep
):
    return await services.get_owned(conversation_id, auth.tenant_id, session)


@conversations_router.get(
    "/conversations/{conversation_id}/messages",
    response_model=list[MessageOut],
)
async def get_messages(
    conversation_id: uuid.UUID, auth: AuthDep, session: AsyncSessionDep
):
    await services.get_owned(conversation_id, auth.tenant_id, session)
    return await services.list_messages(
        conversation_id=conversation_id, session=session
    )


@conversations_router.delete(
    "/conversations/{conversation_id}", status_code=204
)
async def delete_conversation(
    conversation_id: uuid.UUID, auth: AuthDep, session: AsyncSessionDep
):
    conv = await services.get_owned(conversation_id, auth.tenant_id, session)
    conv.is_deleted = True
    session.add(conv)
    await session.commit()


# ------------------------------------------------------------------ admin
@admin_conversations_router.get(
    "/tenants/{tenant_id}/conversations",
    response_model=list[ConversationOut],
)
async def admin_list_conversations(
    tenant_id: int,
    session: AsyncSessionDep,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
):
    return await services.list_conversations(
        tenant_id=tenant_id, limit=limit, offset=offset, session=session
    )


@admin_conversations_router.get(
    "/conversations/{conversation_id}/messages",
    response_model=list[MessageOut],
)
async def admin_get_messages(
    conversation_id: uuid.UUID, session: AsyncSessionDep
):
    if not await session.get(Conversation, conversation_id):
        raise ResourceNotFoundException("Conversation", str(conversation_id))
    return await services.list_messages(
        conversation_id=conversation_id, session=session
    )
