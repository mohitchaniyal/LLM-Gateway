"""The hot path shared by the stateless and conversation endpoints:
resolve model -> budget -> rate limit -> provider call -> finalize
(metrics, spend, TPM reconcile, usage event to Celery)."""

import logging
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import anyio
from fastapi import HTTPException, status
from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode
from sqlalchemy.orm import noload
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from llm_gateway.apps.config.models import Vendor, VendorModel
from llm_gateway.apps.inference import ratelimit
from llm_gateway.apps.tenants.services import AuthContext
from llm_gateway.apps.usage.services import compute_cost, publish_request_log
from llm_gateway.common.helpers import ist_now
from llm_gateway.core import telemetry as tm
from llm_gateway.core.llm import (
    ChatMessage,
    Completion,
    Delta,
    Done,
    ProviderError,
    Usage,
    estimate_messages_tokens,
    get_provider,
)
from llm_gateway.core.security import decrypt_api_key

log = logging.getLogger(__name__)


def new_request_id() -> str:
    return uuid.uuid4().hex


def current_trace_id() -> str | None:
    ctx = trace.get_current_span().get_span_context()
    return format(ctx.trace_id, "032x") if ctx.is_valid else None


def provider_http_error(exc: ProviderError) -> HTTPException:
    """Map an upstream error to what the caller should see. Upstream
    401/403 means the gateway's vendor key is wrong, not the caller's."""
    if exc.status_code == 429:
        code = status.HTTP_429_TOO_MANY_REQUESTS
    elif exc.status_code in (400, 404, 413, 422):
        code = exc.status_code
    else:
        code = status.HTTP_502_BAD_GATEWAY
    return HTTPException(code, detail=f"Upstream error: {exc.message}")


async def resolve_model(
    name: str, auth: AuthContext, session: AsyncSession
) -> tuple[VendorModel, Vendor]:
    if auth.allowed_models is not None and name not in auth.allowed_models:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail=f"Model '{name}' is not allowed for this key",
        )
    result = await session.exec(
        select(VendorModel, Vendor)
        .join(Vendor, col(VendorModel.vendor_id) == col(Vendor.id))
        .where(
            VendorModel.name == name,
            col(VendorModel.is_deleted).is_(False),
            col(Vendor.is_active).is_(True),
            col(Vendor.is_deleted).is_(False),
        )
        .options(
            noload(Vendor.models),  # type: ignore[arg-type]
            noload(Vendor.tiers),  # type: ignore[arg-type]
        )
        .limit(1)
    )
    row = result.first()
    if not row:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, detail=f"Model '{name}' not found"
        )
    return row


@dataclass
class GatewayCall:
    auth: AuthContext
    model: VendorModel
    vendor: Vendor
    request_id: str = field(default_factory=new_request_id)
    conversation_id: str | None = None
    reservation: ratelimit.Reservation | None = None

    @classmethod
    async def prepare(
        cls,
        *,
        auth: AuthContext,
        model_name: str,
        session: AsyncSession,
    ) -> "GatewayCall":
        model, vendor = await resolve_model(model_name, auth, session)
        await ratelimit.check_budget(auth)
        trace.get_current_span().set_attribute("llm.model", model.name)
        return cls(auth=auth, model=model, vendor=vendor)

    async def reserve(
        self, messages: list[ChatMessage], max_tokens: int
    ) -> None:
        estimated = estimate_messages_tokens(messages) + max_tokens
        self.reservation = await ratelimit.reserve(self.auth, estimated)

    async def stream(
        self,
        messages: list[ChatMessage],
        *,
        max_tokens: int,
        temperature: float | None,
    ) -> AsyncIterator[Delta | Done]:
        provider = get_provider(
            self.vendor.name, decrypt_api_key(self.vendor.api_key)
        )
        span = tm.tracer.start_span(
            "llm.call",
            attributes={
                "llm.vendor": self.vendor.name,
                "llm.model": self.model.name,
                "llm.request.max_tokens": max_tokens,
                "llm.request.messages": len(messages),
                "tenant.id": self.auth.tenant_id,
                "gateway.request_id": self.request_id,
            },
        )
        trace_id = current_trace_id()
        started = time.perf_counter()
        usage = Usage()
        error: str | None = None
        try:
            async for event in provider.stream(
                model=self.model.name,
                messages=messages,
                max_tokens=max_tokens,
                temperature=temperature,
            ):
                if isinstance(event, Done):
                    usage = event.usage
                yield event
        except ProviderError as exc:
            error = f"{exc.status_code}: {exc.message}"
            raise
        except BaseException as exc:  # includes client disconnects
            error = f"{type(exc).__name__}: {exc}"[:500]
            raise
        finally:
            # Shielded: must finish even if the request was cancelled.
            with anyio.CancelScope(shield=True):
                await self._finalize(span, trace_id, started, usage, error)

    async def complete(
        self,
        messages: list[ChatMessage],
        *,
        max_tokens: int,
        temperature: float | None,
    ) -> Completion:
        parts: list[str] = []
        done = Done()
        try:
            async for event in self.stream(
                messages, max_tokens=max_tokens, temperature=temperature
            ):
                if isinstance(event, Delta):
                    parts.append(event.text)
                else:
                    done = event
        except ProviderError as exc:
            raise provider_http_error(exc) from exc
        return Completion("".join(parts), done.usage, done.finish_reason)

    async def _finalize(
        self,
        span: trace.Span,
        trace_id: str | None,
        started: float,
        usage: Usage,
        error: str | None,
    ) -> None:
        latency = time.perf_counter() - started
        cost = compute_cost(self.model, usage)
        status_label = "error" if error else "success"
        tenant, model = self.auth.tenant_name, self.model.name
        try:
            if self.reservation:
                await ratelimit.reconcile(self.reservation, usage.total)
            await ratelimit.add_spend(self.auth.tenant_id, float(cost))

            tm.REQUESTS.labels(tenant, model, status_label).inc()
            tm.LATENCY.labels(model).observe(latency)
            for kind, value in (
                ("input", usage.input_tokens),
                ("output", usage.output_tokens),
                ("cached", usage.cached_tokens),
            ):
                if value:
                    tm.TOKENS.labels(tenant, model, kind).inc(value)
            if cost:
                tm.COST.labels(tenant, model).inc(float(cost))

            span.set_attributes(
                {
                    "llm.tokens.input": usage.input_tokens,
                    "llm.tokens.output": usage.output_tokens,
                    "llm.tokens.cached": usage.cached_tokens,
                    "llm.cost_usd": float(cost),
                }
            )
            if error:
                span.set_status(Status(StatusCode.ERROR, error))

            await publish_request_log(
                {
                    "request_id": self.request_id,
                    "trace_id": trace_id,
                    "tenant_id": self.auth.tenant_id,
                    "virtual_key_id": self.auth.key_id,
                    "conversation_id": self.conversation_id,
                    "vendor_name": self.vendor.name,
                    "model_name": model,
                    "input_tokens": usage.input_tokens,
                    "output_tokens": usage.output_tokens,
                    "cached_tokens": usage.cached_tokens,
                    "cache_write_tokens": usage.cache_write_tokens,
                    "cost_usd": str(cost),
                    "latency_ms": int(latency * 1000),
                    "status": status_label,
                    "error": error,
                    "created_at": ist_now().isoformat(),
                }
            )
        except Exception:
            log.exception("finalize failed for request %s", self.request_id)
        finally:
            span.end()


async def prime_stream(
    stream: AsyncIterator[Delta | Done],
) -> AsyncIterator[Delta | Done]:
    """Pull the first event before the HTTP response starts, so upstream
    errors become a proper status code instead of a broken 200 stream."""
    try:
        first = await anext(stream)
    except ProviderError as exc:
        raise provider_http_error(exc) from exc

    async def chained() -> AsyncIterator[Delta | Done]:
        yield first
        async for event in stream:
            yield event

    return chained()
