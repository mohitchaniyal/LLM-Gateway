# Deployment

- [Quick start (Docker Compose)](#quick-start-docker-compose)
- [Services and ports](#services-and-ports)
- [Configuration](#configuration)
- [First-time setup](#first-time-setup)
- [Database migrations](#database-migrations)
- [Scaling](#scaling)
- [Production checklist](#production-checklist)
- [Operations](#operations)
- [Local development](#local-development)
- [Troubleshooting](#troubleshooting)

## Quick start (Docker Compose)

Requirements: Docker with Compose v2. Nothing else: the image builds the
Python app with `uv` and the React UI in a Node stage.

```bash
cp .env.example .env
# Generate the two secrets and put them in .env:
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"  # API_KEY_ENCRYPTION_KEY
python3 -c "import secrets; print(secrets.token_urlsafe(32))"                               # ADMIN_API_KEY

docker compose up -d --build
docker compose ps            # api should become "healthy"
uv run --env-file .env python scripts/smoke_test.py    # optional end-to-end check
```

Startup order is handled by health checks: Postgres → `migrate` (runs
`alembic upgrade head`, then exits) → `api` and `worker`. Redis and RabbitMQ
must be healthy before the API and workers start.

Open http://localhost:8000/ui and sign in to the admin panel with
`ADMIN_API_KEY`.

## Services and ports

| Service | Image | Port (host) | Purpose |
|---|---|---|---|
| `api` | `llm-gateway:local` | 8000 | API, web UI (`/ui`), `/metrics`, `/health` |
| `worker` | `llm-gateway:local` | – | Celery worker, queues `default` and `llm`, concurrency 4 |
| `beat` | `llm-gateway:local` | – | Celery beat (periodic tasks). **Exactly one** |
| `migrate` | `llm-gateway:local` | – | One-shot `alembic upgrade head` |
| `postgres` | `postgres:17-alpine` | 5432 | Database (schema `llm_gateway`), volume `pgdata` |
| `redis` | `redis:7-alpine` | 6379 | Cache, rate limits, spend counters, locks |
| `rabbitmq` | `rabbitmq:4-management-alpine` | 5672, 15672 (UI) | Celery broker, volume `rabbitmq` |
| `otel-collector` | `otel/opentelemetry-collector-contrib` | 4318 | Receives OTLP traces, forwards to Jaeger |
| `jaeger` | `jaegertracing/jaeger` | 16686 (UI) | Trace storage and UI (in-memory) |
| `prometheus` | `prom/prometheus` | 9090 | Scrapes the API and RabbitMQ |
| `grafana` | `grafana/grafana` | 3000 | "LLM Gateway" dashboard (provisioned) |

Default credentials in Compose (local use only): Postgres and RabbitMQ
`gateway` / `gateway`; Grafana allows anonymous admin access.

All app containers share one image and differ only in their command:

```bash
uvicorn llm_gateway.main:app --host 0.0.0.0 --port 8000           # api
celery -A llm_gateway.worker worker -l info -Q default,llm         # worker
celery -A llm_gateway.worker beat -l info                          # beat
alembic upgrade head                                               # migrate
```

## Configuration

All settings are environment variables (`src/llm_gateway/core/config.py`).
Compose reads secrets from `.env` and overrides the hostnames to the container
names.

**Required**

| Variable | Description |
|---|---|
| `API_KEY_ENCRYPTION_KEY` | Fernet key used to encrypt vendor API keys at rest. **Losing it makes stored vendor keys unreadable; changing it requires re-entering them** |
| `ADMIN_API_KEY` | Secret for the admin API and admin panel (`X-Admin-Key`) |
| `SYNC_DB_WRITER` | `postgresql+psycopg://user:pass@host:5432/db` (workers, migrations) |
| `SYNC_DB_READER` | Same form; read replica if you have one |
| `ASYNC_DB_WRITER` | `postgresql+asyncpg://user:pass@host:5432/db` (API) |
| `ASYNC_DB_READER` | Same form; used for usage and request-log reads |

**Optional**

| Variable | Default | Description |
|---|---|---|
| `REDIS_URL` | `redis://localhost:6379/0` | Redis connection |
| `CELERY_BROKER_URL` | `amqp://guest:guest@localhost:5672//` | RabbitMQ connection |
| `OTEL_ENABLED` | `true` | Turn tracing on or off |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | `http://localhost:4318` | OTLP/HTTP endpoint (collector) |
| `OTEL_SERVICE_NAME` | `llm-gateway` | Service name; workers report as `<name>-worker` |
| `LOG_LEVEL` | `INFO` | Root log level |
| `UI_DIST_DIR` | `<repo>/frontend/dist` | Built UI to serve at `/ui`. If missing, the UI routes are not registered |
| `PROVIDER_TIMEOUT_SECONDS` | `120` | HTTP timeout for provider calls |
| `DEFAULT_MAX_TOKENS` | `1024` | Used when a request omits `max_tokens` |
| `VIRTUAL_KEY_CACHE_TTL` | `60` | Seconds a key's auth data stays cached in Redis |
| `CONVERSATION_LOCK_TTL` | `120` | Seconds a conversation turn lock lives (covers crashed requests) |
| `CONTEXT_SAFETY_MARGIN_TOKENS` | `512` | Headroom kept free when fitting history into the context window |
| `SUMMARIZE_THRESHOLD` | `0.6` | Summarize when unsummarized history passes this share of the window |
| `SUMMARY_KEEP_RECENT` | `6` | Newest messages never folded into the summary |

The Postgres role needs its `search_path` to include the `llm_gateway`
schema. `docker/postgres/init.sql` does this for Compose; on another database
run the same two statements once:

```sql
CREATE SCHEMA IF NOT EXISTS llm_gateway AUTHORIZATION gateway;
ALTER ROLE gateway SET search_path TO llm_gateway, public;
```

## First-time setup

Use the admin panel (`/ui/admin`) or the API ([reference](api.md#admin-api-admin-key)):

1. **Vendors & models** → add a vendor (`openai`, `anthropic`, `nvidia`,
   `groq`, `cohere`, or `mock` for testing), a tier, and models with their
   prices and context windows. See [Providers](api.md#providers) for each
   vendor's model names.
2. **Tenants** → create a tenant, optionally with a monthly budget.
3. Open the tenant → **Keys** → create a virtual key. Copy it; it is shown
   once.
4. Give the key to the tenant. They can use it with any OpenAI SDK
   (`base_url = http://<gateway>/v1`) or in the tenant panel at `/ui/tenant`.

## Database migrations

Migrations live in `alembic/versions` and run automatically through the
`migrate` service on every `docker compose up`.

```bash
# After changing models: generate a migration against a running database
uv run --env-file .env alembic revision --autogenerate -m "describe change"
# Review the file (autogenerate turns renames into drop + create), then:
uv run --env-file .env alembic upgrade head
uv run --env-file .env alembic check      # "No new upgrade operations detected."
uv run --env-file .env alembic downgrade -1   # roll back one revision
```

Always run migrations before starting a new API/worker version. Compose
enforces this order with `service_completed_successfully`.

## Scaling

| Component | How to scale | Notes |
|---|---|---|
| API | More containers behind a load balancer | Stateless. Run **one uvicorn process per container**: Prometheus metrics are per process, so scrape every container |
| Workers | More containers, or `--concurrency` | Stateless. Run a separate pool for the `llm` queue (`-Q llm`) if summaries are slow |
| Beat | **Never more than one** | Two beats schedule every task twice |
| Postgres | Vertical; read replica via `*_READER` URLs | Usage and request-log reads use the reader engine |
| Redis | Vertical; Redis Sentinel or a managed service | All data in Redis can be rebuilt (see [Redis keys](architecture.md#redis-keys)) |
| RabbitMQ | Managed service or a cluster with quorum queues | Queues are durable; tasks are acked late |

Example: three API containers and two workers with Compose (remove the fixed
`ports:` mapping on `api` and put a load balancer in front):

```bash
docker compose up -d --scale api=3 --scale worker=2
```

Then list each API container as a Prometheus target, or use Docker or
Kubernetes service discovery.

Rough sizing: the gateway adds about 10–20 ms per request (Redis
round-trips and a few small queries); end-to-end latency is dominated by the
provider. Requests give their database connection back before calling the
provider, so one API process holds many concurrent streams, not just as many
as its connection pool (15).

Measured on a laptop (8 CPUs, one API process, mock provider, non-streaming):

| Provider reply time | Concurrent requests | Throughput | Median latency |
|---|---|---|---|
| ~0.13 s | 30 | ~120 req/s | 235 ms |
| ~0.85 s | 60 | ~63 req/s | 845 ms |
| ~0.85 s | 120 | ~109 req/s | 1.0 s |

With fast replies, one process tops out at about 120 req/s on CPU; add API
processes or containers to go further. With real models, the usual limits
are the providers' own rate limits.

## Production checklist

- [ ] **Secrets**: strong `ADMIN_API_KEY`; `API_KEY_ENCRYPTION_KEY` stored in
      a secret manager and backed up; nothing in the image or Git (`.env` is
      ignored).
- [ ] **Credentials**: change the Compose defaults for Postgres and RabbitMQ;
      turn off Grafana anonymous admin (`GF_AUTH_ANONYMOUS_ENABLED=false`)
      and set an admin password.
- [ ] **TLS** in front of the API (load balancer or reverse proxy). Keys
      travel in headers.
- [ ] **Network**: expose only the API (and the UI through it). Keep
      Postgres, Redis, RabbitMQ, the collector, Jaeger, Prometheus and Grafana
      private.
- [ ] **Admin access**: restrict `/api/v1/admin`, `/api/v1/config` and
      `/ui/admin` to trusted networks if you can.
- [ ] **Managed state**: Postgres with backups and point-in-time recovery;
      persistent RabbitMQ.
- [ ] **Tracing storage**: Jaeger in Compose keeps traces in memory. Use a
      persistent backend (Jaeger with Elasticsearch/Cassandra, Grafana Tempo)
      or a hosted OTLP endpoint; consider sampling ([how](observability.md#sampling)).
- [ ] **Retention**: `request_logs` and `messages` grow without limit. Add a
      retention job or partition `request_logs` by month.
- [ ] **Beat**: exactly one instance.
- [ ] **Health checks**: `GET /health` for the API; `celery inspect ping`
      for workers.
- [ ] **Alerts** on the metrics in [observability](observability.md#suggested-alerts).

## Operations

```bash
docker compose logs -f api worker              # JSON logs with trace ids
docker compose exec worker celery -A llm_gateway.worker inspect ping
docker compose exec worker celery -A llm_gateway.worker call llm_gateway.apps.usage.tasks.rollup_usage
docker compose exec postgres psql -U gateway llm_gateway
docker compose exec redis redis-cli --scan --pattern 'spend:*'
```

- **Upgrade:** `git pull && docker compose up -d --build`. Migrations run
  first.
- **Backup:** `docker compose exec postgres pg_dump -U gateway llm_gateway > backup.sql`.
  Redis needs no backup.
- **Revoke a leaked key:** admin panel → tenant → Keys → Revoke, or
  `DELETE /api/v1/admin/keys/{id}`. Effective on the next request.
- **Rotate a vendor key:** there is no update endpoint yet. Either delete
  and re-create the vendor with the new key (then re-add its tiers and
  models), or write the new key straight into the database:

  ```bash
  docker compose exec api python -c \
    "from llm_gateway.core.security import encrypt_api_key; print(encrypt_api_key('sk-NEW'))"
  # then: UPDATE vendors SET api_key = '<output>' WHERE name = 'openai';
  ```
- **Stop everything:** `docker compose down` (keeps data) or
  `docker compose down -v` (also deletes the Postgres and RabbitMQ volumes).

## Local development

Run the infrastructure in Docker and the app on your machine with hot reload:

```bash
docker compose up -d postgres redis rabbitmq otel-collector jaeger
uv sync
uv run --env-file .env alembic upgrade head
uv run --env-file .env fastapi dev                                        # API on :8000
uv run --env-file .env celery -A llm_gateway.worker worker -Q default,llm -l info
uv run --env-file .env celery -A llm_gateway.worker beat -l info
```

Frontend with hot reload (proxies `/v1` and `/api` to `:8000`):

```bash
cd frontend
npm install
npm run dev            # http://localhost:5173/ui/
npm run build          # writes frontend/dist, served by FastAPI at /ui
# Without a local Node: docker run --rm -v "$PWD":/app -w /app node:22-alpine npm run build
```

Tests and linting:

```bash
uv run pytest                  # unit tests, no Docker needed
uv run ruff check src tests && uv run ruff format --check src tests
```

## Troubleshooting

| Symptom | Likely cause and fix |
|---|---|
| `migrate` exits non-zero | Check `docker compose logs migrate`. Usually the database is unreachable or the role lacks the `llm_gateway` schema/search path |
| API never becomes healthy | `/health` pings Redis; check `docker compose logs api` and that Redis is up |
| Every admin call returns 401 | `X-Admin-Key` doesn't match `ADMIN_API_KEY` in the API container's environment (rebuild/restart after editing `.env`) |
| Gateway returns 404 "Model … not found" | The model name doesn't exist, or its vendor is inactive |
| Gateway returns 502 "Upstream error: 401…" | The vendor's API key is wrong or revoked |
| `request_logs` stay empty | Workers aren't consuming: `celery inspect ping`, check RabbitMQ at :15672 for queue depth |
| Usage charts empty but requests logged | Rollups run every 5 minutes; trigger `rollup_usage` manually (see [Operations](#operations)) |
| No traces in Jaeger | Check `OTEL_ENABLED`, the collector logs, and wait ~5 s (spans are exported in batches) |
| `/ui` returns 404 | The UI wasn't built: `frontend/dist/index.html` must exist (or set `UI_DIST_DIR`) |
| `docker compose up` fails on a port | Another local service uses 5432/6379/5672/8000; stop it or change the host port in `docker-compose.yml` |
