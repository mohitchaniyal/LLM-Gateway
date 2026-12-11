"""Tracing (OpenTelemetry -> OTel Collector -> Jaeger), Prometheus metrics
and JSON logging with trace ids."""

import json
import logging
import sys

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
    OTLPSpanExporter,
)
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.instrumentation.redis import RedisInstrumentor
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from prometheus_client import Counter, Histogram

from llm_gateway.core.config import get_settings

tracer = trace.get_tracer("llm_gateway")

# ---------------------------------------------------------------- metrics
REQUESTS = Counter(
    "llm_requests_total",
    "LLM requests through the gateway",
    ["tenant", "model", "status"],
)
TOKENS = Counter(
    "llm_tokens_total", "Tokens processed", ["tenant", "model", "type"]
)
COST = Counter("llm_cost_usd_total", "Cost in USD", ["tenant", "model"])
LATENCY = Histogram(
    "llm_latency_seconds",
    "End-to-end provider latency",
    ["model"],
    buckets=(0.25, 0.5, 1, 2, 4, 8, 16, 32, 64, 120),
)
RATE_LIMITED = Counter(
    "rate_limit_rejections_total",
    "Requests rejected by rate limits or budgets",
    ["tenant", "reason"],
)
CONVERSATION_TURNS = Counter(
    "conversation_turns_total", "Conversation turns", ["tenant", "model"]
)
CONTEXT_TOKENS = Histogram(
    "context_tokens",
    "Estimated history tokens sent to the LLM per turn",
    buckets=(256, 1024, 4096, 16384, 65536, 131072, 262144),
)
FALLBACKS = Counter(
    "llm_fallbacks_total",
    "Requests answered by the fallback model after the primary failed",
    ["tenant", "from_model", "to_model"],
)
LOCK_CONFLICTS = Counter(
    "conversation_lock_conflicts_total",
    "Turns rejected because another turn was in flight",
)


# ---------------------------------------------------------------- logging
class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": self.formatTime(record),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        ctx = trace.get_current_span().get_span_context()
        if ctx.is_valid:
            payload["trace_id"] = format(ctx.trace_id, "032x")
            payload["span_id"] = format(ctx.span_id, "016x")
        for key in ("request_id", "tenant_id", "conversation_id"):
            if hasattr(record, key):
                payload[key] = getattr(record, key)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def setup_logging() -> None:
    # sys.__stdout__: Celery swaps sys.stdout for a logging proxy in workers
    handler = logging.StreamHandler(sys.__stdout__)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(get_settings().LOG_LEVEL)


# ---------------------------------------------------------------- tracing
_configured = False


def setup_tracing(service_name: str) -> None:
    """Configure the tracer provider and library instrumentation.
    FastAPI and Celery are instrumented by their entrypoints."""
    global _configured
    settings = get_settings()
    if _configured or not settings.OTEL_ENABLED:
        return
    provider = TracerProvider(
        resource=Resource.create({"service.name": service_name})
    )
    provider.add_span_processor(
        BatchSpanProcessor(
            OTLPSpanExporter(
                endpoint=f"{settings.OTEL_EXPORTER_OTLP_ENDPOINT}/v1/traces"
            )
        )
    )
    trace.set_tracer_provider(provider)
    HTTPXClientInstrumentor().instrument()
    RedisInstrumentor().instrument()
    _configured = True


def instrument_engine(engine) -> None:
    """Trace SQL statements on one engine. The global SQLAlchemy hook does
    not attach query events to async engines, so engines opt in here."""
    if _configured:
        SQLAlchemyInstrumentor().instrument(
            engine=getattr(engine, "sync_engine", engine),
            enable_commenter=False,
        )
