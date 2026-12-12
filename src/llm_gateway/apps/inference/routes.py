"""Stateless, OpenAI-compatible endpoints: point any OpenAI SDK at
`<gateway>/v1` with a virtual key as the API key."""

import json
import time

from fastapi import APIRouter
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.orm import noload
from sqlmodel import col, select

from llm_gateway.apps.config.models import Vendor, VendorModel
from llm_gateway.apps.inference.schemas import (
    ChatCompletionRequest,
    ModelInfo,
    ModelList,
    openai_usage,
)
from llm_gateway.apps.inference.services import (
    GatewayCall,
    fallback_headers,
    prime_stream,
)
from llm_gateway.apps.tenants.dependencies import AuthDep
from llm_gateway.core.config import get_settings
from llm_gateway.core.db import release_connection
from llm_gateway.core.dependencies import AsyncSessionDep
from llm_gateway.core.llm import Delta

inference_router = APIRouter(prefix="/v1", tags=["inference"])


@inference_router.get("/models", response_model=ModelList)
async def list_models(auth: AuthDep, session: AsyncSessionDep):
    result = await session.exec(
        select(VendorModel, Vendor)
        .join(Vendor, col(VendorModel.vendor_id) == col(Vendor.id))
        .where(
            col(VendorModel.is_deleted).is_(False),
            col(Vendor.is_active).is_(True),
            col(Vendor.is_deleted).is_(False),
        )
        .options(noload(Vendor.models), noload(Vendor.tiers))  # type: ignore[arg-type]
        .order_by(col(VendorModel.name))
    )
    seen: dict[str, ModelInfo] = {}
    for model, vendor in result.all():
        if auth.allowed_models is not None and (
            model.name not in auth.allowed_models
        ):
            continue
        seen.setdefault(
            model.name,
            ModelInfo(
                id=model.name,
                owned_by=vendor.name,
                context_window=model.context_window,
            ),
        )
    return ModelList(data=list(seen.values()))


@inference_router.post("/chat/completions")
async def chat_completions(
    payload: ChatCompletionRequest, auth: AuthDep, session: AsyncSessionDep
):
    call = await GatewayCall.prepare(
        auth=auth,
        model_name=payload.model,
        session=session,
        fallback_model_name=payload.fallback_model,
    )
    # All database reads are done: don't hold a connection during the call
    await release_connection(session)
    messages = [m.to_chat_message() for m in payload.messages]
    max_tokens = (
        payload.max_completion_tokens
        or payload.max_tokens
        or get_settings().DEFAULT_MAX_TOKENS
    )
    await call.reserve(messages, max_tokens)

    completion_id = f"chatcmpl-{call.request_id}"
    created = int(time.time())
    headers = {"X-Request-Id": call.request_id}

    if not payload.stream:
        result = await call.complete(
            messages, max_tokens=max_tokens, temperature=payload.temperature
        )
        return JSONResponse(
            {
                "id": completion_id,
                "object": "chat.completion",
                "created": created,
                # Like OpenAI: the model that actually answered
                "model": call.model.name,
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": result.text,
                        },
                        "finish_reason": result.finish_reason,
                    }
                ],
                "usage": openai_usage(result.usage),
            },
            headers=headers | fallback_headers(call),
        )

    events = await prime_stream(
        call.stream(
            messages, max_tokens=max_tokens, temperature=payload.temperature
        )
    )

    def chunk(delta: dict, finish_reason=None, usage=None) -> str:
        body = {
            "id": completion_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": call.model.name,
            "choices": [
                {
                    "index": 0,
                    "delta": delta,
                    "finish_reason": finish_reason,
                }
            ],
        }
        if usage is not None:
            body["usage"] = usage
        return f"data: {json.dumps(body)}\n\n"

    async def sse():
        yield chunk({"role": "assistant", "content": ""})
        try:
            async for event in events:
                if isinstance(event, Delta):
                    yield chunk({"content": event.text})
                else:
                    yield chunk(
                        {},
                        finish_reason=event.finish_reason,
                        usage=openai_usage(event.usage),
                    )
        except Exception as exc:
            err = {"error": {"message": str(exc), "type": "upstream_error"}}
            yield f"data: {json.dumps(err)}\n\n"
        yield "data: [DONE]\n\n"

    # prime_stream already ran: any fallback has happened by now
    return StreamingResponse(
        sse(),
        media_type="text/event-stream",
        headers=headers | fallback_headers(call),
    )
