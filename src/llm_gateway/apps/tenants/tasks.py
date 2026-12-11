import logging
from datetime import UTC, datetime

from sqlmodel import Session, select

from llm_gateway.apps.tenants.models import VirtualKey
from llm_gateway.apps.tenants.services import key_cache_name
from llm_gateway.core.db import get_engine
from llm_gateway.core.redis import get_sync_redis
from llm_gateway.worker import celery_app

log = logging.getLogger(__name__)


@celery_app.task
def expire_keys() -> int:
    """Deactivate keys past their expiry and drop them from the cache."""
    with Session(get_engine()) as session:
        keys = session.exec(
            select(VirtualKey).where(
                VirtualKey.is_active,
                VirtualKey.expires_at <= datetime.now(UTC),  # type: ignore[operator]
            )
        ).all()
        for key in keys:
            key.is_active = False
            session.add(key)
        session.commit()
        if keys:
            get_sync_redis().delete(*[key_cache_name(k.key_hash) for k in keys])
    log.info("expired %d virtual keys", len(keys))
    return len(keys)
