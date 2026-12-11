from functools import lru_cache

import redis
import redis.asyncio as aredis

from llm_gateway.core.config import get_settings


@lru_cache
def get_redis() -> aredis.Redis:
    """Async client for the API process."""
    return aredis.from_url(get_settings().REDIS_URL, decode_responses=True)


@lru_cache
def get_sync_redis() -> redis.Redis:
    """Sync client for Celery workers."""
    return redis.from_url(get_settings().REDIS_URL, decode_responses=True)
