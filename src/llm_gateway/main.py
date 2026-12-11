from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
)
from fastapi.staticfiles import StaticFiles
from opentelemetry.instrumentation.celery import CeleryInstrumentor
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from llm_gateway.apps.config.routes import config_router
from llm_gateway.apps.conversations.routes import (
    admin_conversations_router,
    conversations_router,
)
from llm_gateway.apps.inference.routes import inference_router
from llm_gateway.apps.tenants.routes import tenants_router
from llm_gateway.apps.usage.routes import tenant_usage_router, usage_router
from llm_gateway.core.config import get_settings
from llm_gateway.core.llm import get_http_client
from llm_gateway.core.redis import get_redis
from llm_gateway.core.telemetry import setup_logging, setup_tracing

settings = get_settings()
setup_logging()
setup_tracing(settings.OTEL_SERVICE_NAME)
# Instrumenting Celery here propagates the trace into published tasks.
CeleryInstrumentor().instrument()


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    await get_http_client().aclose()
    await get_redis().aclose()


app = FastAPI(
    title="LLM Gateway",
    description="Multi-tenant LLM gateway with virtual keys, rate limits, "
    "conversations, usage tracking and tracing.",
    version="0.1.0",
    lifespan=lifespan,
)


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail},
        headers=exc.headers,
    )


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    import logging

    logging.getLogger("llm_gateway").exception("unhandled error")
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": "Internal server error"},
    )


@app.get("/health", include_in_schema=False)
async def health():
    await get_redis().ping()
    return {"status": "ok"}


@app.get("/metrics", include_in_schema=False)
async def metrics():
    return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)


# Gateway (virtual-key auth)
app.include_router(inference_router)
app.include_router(conversations_router)
app.include_router(tenant_usage_router)

# Admin (X-Admin-Key auth)
app.include_router(config_router, prefix="/api/v1")
app.include_router(tenants_router, prefix="/api/v1")
app.include_router(usage_router, prefix="/api/v1")
app.include_router(admin_conversations_router, prefix="/api/v1")


# ------------------------------------------------------------------ web UI
UI_DIR = Path(
    settings.UI_DIST_DIR
    or Path(__file__).resolve().parents[2] / "frontend/dist"
).resolve()

if (UI_DIR / "index.html").exists():
    app.mount(
        "/ui/assets",
        StaticFiles(directory=UI_DIR / "assets"),
        name="ui-assets",
    )

    @app.get("/", include_in_schema=False)
    async def root():
        return RedirectResponse("/ui/")

    @app.get("/ui", include_in_schema=False)
    @app.get("/ui/{path:path}", include_in_schema=False)
    async def ui(path: str = ""):
        # Real files (favicon etc.) are served as-is; every other path is a
        # client-side route, so it gets index.html (SPA fallback).
        candidate = (UI_DIR / path).resolve()
        if path and candidate.is_file() and candidate.is_relative_to(UI_DIR):
            return FileResponse(candidate)
        return FileResponse(UI_DIR / "index.html")


FastAPIInstrumentor.instrument_app(
    app,
    excluded_urls="/health,/metrics,/ui",
    # One span per ASGI message is noise (a streamed reply has hundreds).
    exclude_spans=["receive", "send"],
)
