import logging
import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert
from sqlmodel import Session

from llm_gateway.apps.usage.models import RequestLog
from llm_gateway.apps.usage.services import spend_key
from llm_gateway.core.db import get_engine
from llm_gateway.core.redis import get_sync_redis
from llm_gateway.worker import celery_app

log = logging.getLogger(__name__)


@celery_app.task(
    bind=True, max_retries=5, default_retry_delay=5, acks_late=True
)
def log_request(self, event: dict) -> None:
    """Persist one request log. Idempotent on request_id, so a redelivered
    message does not create a duplicate row."""
    row = {
        **event,
        "cost_usd": Decimal(event["cost_usd"]),
        "created_at": datetime.fromisoformat(event["created_at"]),
        "conversation_id": (
            uuid.UUID(event["conversation_id"])
            if event.get("conversation_id")
            else None
        ),
    }
    try:
        with Session(get_engine()) as session:
            session.exec(  # type: ignore[call-overload]
                insert(RequestLog)
                .values(**row)
                .on_conflict_do_nothing(index_elements=["request_id"])
            )
            session.commit()
    except Exception as exc:
        log.exception("log_request failed for %s", event.get("request_id"))
        raise self.retry(exc=exc)


ROLLUP_SQL = text(
    """
    INSERT INTO usage_daily (day, tenant_id, virtual_key_id, model_name,
        requests, errors, input_tokens, output_tokens, cached_tokens,
        cost_usd)
    SELECT (created_at AT TIME ZONE 'UTC')::date, tenant_id, virtual_key_id,
        model_name, count(*), count(*) FILTER (WHERE status <> 'success'),
        sum(input_tokens), sum(output_tokens), sum(cached_tokens),
        sum(cost_usd)
    FROM request_logs
    WHERE created_at >= (now() AT TIME ZONE 'UTC')::date - 1
    GROUP BY 1, 2, 3, 4
    ON CONFLICT ON CONSTRAINT uq_usage_daily_bucket DO UPDATE SET
        requests = EXCLUDED.requests,
        errors = EXCLUDED.errors,
        input_tokens = EXCLUDED.input_tokens,
        output_tokens = EXCLUDED.output_tokens,
        cached_tokens = EXCLUDED.cached_tokens,
        cost_usd = EXCLUDED.cost_usd
    """
)


@celery_app.task
def rollup_usage() -> None:
    """Recompute yesterday's and today's buckets (idempotent)."""
    with Session(get_engine()) as session:
        session.connection().execute(ROLLUP_SQL)
        session.commit()
    log.info("usage rollup complete")


MONTH_SPEND_SQL = text(
    """
    SELECT t.id, t.name, t.monthly_budget_usd, coalesce(sum(r.cost_usd), 0)
    FROM tenants t
    LEFT JOIN request_logs r ON r.tenant_id = t.id
        AND r.created_at >= date_trunc('month', now() AT TIME ZONE 'UTC')
            AT TIME ZONE 'UTC'
    GROUP BY t.id
    """
)


@celery_app.task
def check_budgets() -> None:
    """Re-sync Redis month-to-date spend from Postgres (the source of truth)
    and warn about tenants over budget. The API enforces the budget using
    the Redis counter."""
    redis = get_sync_redis()
    now = datetime.now(UTC)
    with Session(get_engine()) as session:
        rows = session.connection().execute(MONTH_SPEND_SQL).all()
    for tenant_id, name, budget, spent in rows:
        redis.set(spend_key(tenant_id, now), float(spent), ex=40 * 86400)
        if budget is not None and spent >= budget:
            log.warning(
                "tenant over budget",
                extra={"tenant_id": tenant_id, "tenant_name": name},
            )
