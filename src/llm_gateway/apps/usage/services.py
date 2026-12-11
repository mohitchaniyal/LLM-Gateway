import asyncio
import logging
from datetime import UTC, datetime
from decimal import Decimal

from llm_gateway.apps.config.models import VendorModel
from llm_gateway.core.llm import Usage

log = logging.getLogger(__name__)

MILLION = Decimal(1_000_000)


def compute_cost(model: VendorModel, usage: Usage) -> Decimal:
    return (
        usage.input_tokens * model.price_per_m_input_tokens
        + usage.output_tokens * model.price_per_m_output_tokens
        + usage.cached_tokens * model.price_per_m_cached_tokens
        + usage.cache_write_tokens * model.price_per_m_cache_writes_tokens
    ) / MILLION


def spend_key(tenant_id: int, when: datetime | None = None) -> str:
    when = when or datetime.now(UTC)
    return f"spend:{tenant_id}:{when:%Y-%m}"


async def publish_request_log(event: dict) -> None:
    """Hand the usage event to Celery without blocking the event loop.
    Failures are logged, never raised: the caller already has its answer."""
    from llm_gateway.apps.usage.tasks import log_request

    try:
        await asyncio.to_thread(log_request.apply_async, args=[event])
    except Exception:
        log.exception("failed to publish usage event %s", event["request_id"])
