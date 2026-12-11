import asyncio
import logging
import uuid
from decimal import Decimal

import httpx
from sqlalchemy.dialects.postgresql import insert
from sqlmodel import Session, col, select

from llm_gateway.apps.config.models import Vendor, VendorModel
from llm_gateway.apps.conversations.models import Conversation, Message
from llm_gateway.apps.usage.models import RequestLog
from llm_gateway.apps.usage.services import compute_cost, spend_key
from llm_gateway.common.helpers import ist_now
from llm_gateway.core.config import get_settings
from llm_gateway.core.db import get_engine
from llm_gateway.core.llm import ChatMessage, complete, get_provider
from llm_gateway.core.redis import get_sync_redis
from llm_gateway.core.security import decrypt_api_key
from llm_gateway.worker import celery_app

log = logging.getLogger(__name__)

SUMMARY_SYSTEM = (
    "You maintain a running summary of a conversation between a user and "
    "an AI assistant. Merge the existing summary with the new messages. "
    "Keep facts, names, numbers, decisions, user preferences and open "
    "questions. Be concise; write in the third person; output only the "
    "summary."
)


async def _summarize(vendor: Vendor, model: str, prompt: str):
    settings = get_settings()
    # A fresh client per run: each Celery task has its own event loop.
    async with httpx.AsyncClient(
        timeout=settings.PROVIDER_TIMEOUT_SECONDS
    ) as client:
        provider = get_provider(
            vendor.name, decrypt_api_key(vendor.api_key), client
        )
        return await complete(
            provider,
            model=model,
            messages=[
                ChatMessage("system", SUMMARY_SYSTEM),
                ChatMessage("user", prompt),
            ],
            max_tokens=1024,
        )


@celery_app.task(bind=True, max_retries=3, default_retry_delay=30)
def summarize_conversation(self, conversation_id: str, model_name: str):
    """Fold older messages into `conversations.summary`, keeping the most
    recent SUMMARY_KEEP_RECENT messages verbatim."""
    cid = uuid.UUID(conversation_id)
    redis = get_sync_redis()
    try:
        with Session(get_engine()) as session:
            conv = session.get(Conversation, cid)
            if not conv or conv.is_deleted:
                return
            msgs = session.exec(
                select(Message)
                .where(
                    Message.conversation_id == cid,
                    Message.seq > conv.summary_until_seq,
                )
                .order_by(col(Message.seq))
            ).all()
            keep = get_settings().SUMMARY_KEEP_RECENT
            to_fold = list(msgs[:-keep]) if len(msgs) > keep else []
            # Fold whole user/assistant pairs only
            if to_fold and to_fold[-1].role == "user":
                to_fold.pop()
            if not to_fold:
                return

            row = session.exec(
                select(VendorModel, Vendor)
                .join(Vendor, col(VendorModel.vendor_id) == col(Vendor.id))
                .where(VendorModel.name == model_name)
                .limit(1)
            ).first()
            if not row:
                log.warning("summary model %s not found", model_name)
                return
            model, vendor = row

            transcript = "\n\n".join(
                f"{m.role.upper()}: {m.content}" for m in to_fold
            )
            prompt = (
                f"Existing summary:\n{conv.summary or '(none)'}\n\n"
                f"New messages:\n{transcript}\n\nWrite the updated summary."
            )
            started = ist_now()
            result = asyncio.run(_summarize(vendor, model.name, prompt))

            previous_until = conv.summary_until_seq
            session.refresh(conv, with_for_update=True)
            if conv.summary_until_seq != previous_until:
                return  # another summary run won the race
            conv.summary = result.text.strip()
            conv.summary_until_seq = to_fold[-1].seq
            session.add(conv)

            # Summaries cost money too: bill them to the tenant.
            cost = compute_cost(model, result.usage)
            session.exec(  # type: ignore[call-overload]
                insert(RequestLog)
                .values(
                    request_id=f"summary-{uuid.uuid4().hex}",
                    tenant_id=conv.tenant_id,
                    virtual_key_id=conv.virtual_key_id,
                    conversation_id=cid,
                    vendor_name=vendor.name,
                    model_name=model.name,
                    input_tokens=result.usage.input_tokens,
                    output_tokens=result.usage.output_tokens,
                    cached_tokens=result.usage.cached_tokens,
                    cache_write_tokens=result.usage.cache_write_tokens,
                    cost_usd=cost,
                    latency_ms=int(
                        (ist_now() - started).total_seconds() * 1000
                    ),
                    kind="summary",
                    status="success",
                    created_at=ist_now(),
                )
                .on_conflict_do_nothing(index_elements=["request_id"])
            )
            session.commit()
            if cost > Decimal(0):
                redis.incrbyfloat(spend_key(conv.tenant_id), float(cost))
            log.info(
                "summarized %d messages",
                len(to_fold),
                extra={"conversation_id": conversation_id},
            )
    except Exception as exc:
        log.exception(
            "summary failed", extra={"conversation_id": conversation_id}
        )
        raise self.retry(exc=exc)
    finally:
        redis.delete(f"summarizing:{conversation_id}")
