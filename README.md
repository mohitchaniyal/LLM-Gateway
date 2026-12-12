# LLM Gateway

A multi-tenant LLM gateway: virtual keys per tenant, rate limits and budgets,
conversations with server-side history, usage and cost tracking, and full
tracing. Fully dockerised.

```
Client ──(Bearer vk-…)──► FastAPI ──► OpenAI / Anthropic / mock
                           │  │
                 Redis ◄───┘  └──► RabbitMQ ──► Celery workers ──► Postgres
     (key cache, rate limits,      (usage logs,     (logs, rollups,
      budgets, conv locks)          summaries)       summaries)

OpenTelemetry ──► OTel Collector ──► Jaeger      /metrics ──► Prometheus ──► Grafana
```

**Docs:** [architecture](docs/architecture.md) · [API reference](docs/api.md) ·
[deployment](docs/deployment.md) · [observability & tracing](docs/observability.md)

**Design rule:** the LLM call never goes through the queue. The API does auth,
limits and the provider call itself; Celery handles everything that can
happen after the response (usage logs, rollups, budget sync, key expiry,
conversation summaries).

## Run it

```bash
cp .env.example .env        # fill API_KEY_ENCRYPTION_KEY and ADMIN_API_KEY
docker compose up -d --build
uv run --env-file .env python scripts/smoke_test.py   # end-to-end check
```

| URL | What |
|---|---|
| http://localhost:8000/ui | Web UI: admin panel + tenant panel |
| http://localhost:8000/docs | API docs |
| http://localhost:16686 | Jaeger (traces) |
| http://localhost:3000 | Grafana, "LLM Gateway" dashboard |
| http://localhost:9090 | Prometheus |
| http://localhost:15672 | RabbitMQ UI (gateway / gateway) |

## Web UI

Served by FastAPI at `/ui` (the Docker image builds it in a Node stage).

- **Admin panel** (`/ui/admin`, sign in with `ADMIN_API_KEY`): overview of
  usage and cost across tenants; tenants with budget, activation, virtual keys
  (create with limits/allowed models/expiry, shown once; revoke/reactivate),
  daily usage, recent requests with Jaeger trace links, and a conversation
  reader; vendors, tiers and models with pricing.
- **Tenant panel** (`/ui/tenant`, sign in with a `vk-` key): a streaming chat
  playground on top of conversations, plus usage, spend vs budget and limits.

Keys are kept in `sessionStorage` (cleared when the tab closes).

Frontend dev with hot reload (proxies API calls to the gateway on :8000):

```bash
cd frontend && npm install && npm run dev      # http://localhost:5173/ui/
# no local Node? docker run --rm -v "$PWD":/app -w /app node:22-alpine npm run build
```

`npm run build` writes `frontend/dist`, which a locally run FastAPI serves at
`/ui` too (override the path with `UI_DIST_DIR`).

## Set up a tenant (admin API, header `X-Admin-Key`)

```bash
A="X-Admin-Key: $ADMIN_API_KEY"
# vendor name picks the adapter: openai | anthropic | mock
curl -XPOST localhost:8000/api/v1/config/vendors -H "$A" -H 'content-type: application/json' \
  -d '{"name":"openai","api_key":"sk-...","is_active":true}'
curl -XPOST localhost:8000/api/v1/config/vendors/1/vendor-tiers -H "$A" -H 'content-type: application/json' \
  -d '{"name":"default"}'
curl -XPOST localhost:8000/api/v1/config/vendors/1/vendor-tiers/1/models -H "$A" -H 'content-type: application/json' \
  -d '{"name":"gpt-4o-mini","price_per_m_input_tokens":0.15,"price_per_m_output_tokens":0.6,
       "price_per_m_cached_tokens":0.075,"price_per_m_cache_writes_tokens":0,"context_window":128000}'

curl -XPOST localhost:8000/api/v1/admin/tenants -H "$A" -H 'content-type: application/json' \
  -d '{"name":"acme","monthly_budget_usd":50}'
curl -XPOST localhost:8000/api/v1/admin/tenants/1/keys -H "$A" -H 'content-type: application/json' \
  -d '{"name":"prod","rpm_limit":60,"tpm_limit":100000,"allowed_models":["gpt-4o-mini"]}'
# -> {"key": "vk-…"}  shown once; only its SHA-256 is stored
```

## Use it

**Conversations** (`POST /v1/chat`): send only the new message; the gateway
keeps the history.

```bash
K="Authorization: Bearer vk-…"
curl localhost:8000/v1/chat -H "$K" -H 'content-type: application/json' \
  -d '{"model":"gpt-4o-mini","system":"You are a travel assistant","message":"Planning a trip to Japan"}'
# -> {"conversation_id":"…","message":{…},"usage":{…},"context":{…}}

curl localhost:8000/v1/chat -H "$K" -H 'content-type: application/json' \
  -d '{"model":"gpt-4o-mini","conversation_id":"…","message":"What about food?"}'
```

Add `"stream": true` for SSE events: `start` (carries `conversation_id`),
`delta`, then `done` (usage) or `error`.

- History is trimmed newest-first to fit `context_window - max_tokens - margin`.
- Once unsummarized history passes 60% of the window, a Celery job folds older
  messages into a running summary, keeping the last 6 messages verbatim.
- One turn at a time per conversation (Redis lock); a concurrent turn gets 409.
- Another tenant's conversation id returns 404. A failed LLM call saves nothing.

**OpenAI-compatible, stateless** (`POST /v1/chat/completions`, `GET /v1/models`):
point any OpenAI SDK at `http://localhost:8000/v1` with the virtual key as its
API key.

Self-service: `GET /v1/me` (tenant, limits, spend this month), `GET /v1/usage`,
`GET /v1/requests`.

Other endpoints: `GET /v1/conversations`, `GET|DELETE /v1/conversations/{id}`,
`GET /v1/conversations/{id}/messages`; admin usage at
`/api/v1/admin/tenants/{id}/usage` (daily rollup) and `/requests` (raw logs).

## Limits and budgets

| Check | Where | Response |
|---|---|---|
| Virtual key valid / not expired | Redis cache (60 s), Postgres on miss | 401 |
| Model in key's allow-list | in-memory | 403 |
| Tenant monthly budget | Redis `spend:{tenant}:{month}` | 402 |
| RPM / TPM per key | Redis Lua, per-minute window | 429 + `Retry-After` |

TPM reserves an estimate before the call and corrects it to the real token
count afterwards. Postgres is the source of truth for spend: `check_budgets`
re-syncs the Redis counter every minute.

## Tests

```bash
uv run pytest            # 93 unit tests, ~4 s, no Docker needed
```

Redis is faked with fakeredis (including the Lua rate-limit script), Postgres
with in-memory SQLite, provider APIs with `httpx.MockTransport`, and Celery
publishing is captured. `tests/test_api.py` drives the real FastAPI app over
ASGI. `scripts/smoke_test.py` is the end-to-end check against the running
Docker stack (real Postgres, RabbitMQ, Celery, Jaeger).

| File | Covers |
|---|---|
| `test_llm_providers.py` | OpenAI/Anthropic/NVIDIA/Groq/Cohere stream parsing, usage normalisation, request shape, errors |
| `test_ratelimit.py` | RPM/TPM windows, Retry-After, reconcile, budgets, conversation lock |
| `test_conversation_services.py` | context building, truncation, summaries, saving turns, summary queueing |
| `test_api.py` | auth, admin, key revocation, `/v1/chat/completions`, `/v1/chat`, isolation, 409/429/402/502 |
| `test_pure_helpers.py` | pricing, schema conversion, error mapping, key hashing/encryption |
| `test_ui_and_self_service.py` | `/v1/me`, `/v1/usage` scoping, admin usage, serving the UI (SPA fallback, no path traversal) |
| `test_fallback.py` | `fallback_model`: when it switches and when not, logging, billing, saved model, context window |
| `test_connection_release.py` | no database connection is held while the provider is generating |

## Layout

```
src/llm_gateway/
  main.py            FastAPI app, /metrics, /health
  worker.py          Celery app + beat schedule
  core/              config, db, redis, security, llm (provider adapters), telemetry
  apps/config/       vendors, tiers, models + pricing        (admin)
  apps/tenants/      tenants, virtual keys, auth             (admin)
  apps/inference/    /v1/chat/completions, rate limits, gateway pipeline
  apps/conversations/ /v1/chat, history, locks, summaries
  apps/usage/        request logs, daily rollups, budgets
frontend/            React + Vite UI (admin and tenant panels)
docker/              postgres init, otel-collector, prometheus, grafana
```

Local dev without Docker for the app: `docker compose up -d postgres redis
rabbitmq otel-collector jaeger`, then `uv run alembic upgrade head`,
`uv run fastapi dev`, and `uv run celery -A llm_gateway.worker worker -Q default,llm`.
