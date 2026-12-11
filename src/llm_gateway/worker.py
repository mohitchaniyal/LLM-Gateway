"""Celery app. Run with:

celery -A llm_gateway.worker worker -l info
celery -A llm_gateway.worker beat -l info
"""

from celery import Celery
from celery.signals import worker_process_init
from opentelemetry.instrumentation.celery import CeleryInstrumentor

from llm_gateway.core.config import get_settings
from llm_gateway.core.telemetry import setup_logging, setup_tracing

settings = get_settings()

celery_app = Celery(
    "llm_gateway",
    broker=settings.CELERY_BROKER_URL,
    include=[
        "llm_gateway.apps.usage.tasks",
        "llm_gateway.apps.tenants.tasks",
        "llm_gateway.apps.conversations.tasks",
    ],
)

celery_app.conf.update(
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_ignore_result=True,
    task_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    broker_connection_retry_on_startup=True,
    task_routes={
        "llm_gateway.apps.conversations.tasks.*": {"queue": "llm"},
    },
    task_default_queue="default",
    beat_schedule={
        "rollup-usage": {
            "task": "llm_gateway.apps.usage.tasks.rollup_usage",
            "schedule": 300.0,
        },
        "check-budgets": {
            "task": "llm_gateway.apps.usage.tasks.check_budgets",
            "schedule": 60.0,
        },
        "expire-keys": {
            "task": "llm_gateway.apps.tenants.tasks.expire_keys",
            "schedule": 3600.0,
        },
    },
)


@worker_process_init.connect(weak=False)
def _init_worker(*args, **kwargs):
    # Celery forks worker processes; tracing must be set up in each child.
    setup_logging()
    setup_tracing(f"{settings.OTEL_SERVICE_NAME}-worker")
    CeleryInstrumentor().instrument()
