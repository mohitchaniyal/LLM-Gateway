# Architecture

The gateway sits between your applications and LLM providers. It gives every
tenant its own virtual keys, enforces rate limits and budgets, keeps
conversation history on the server, records usage and cost, and traces every
request end to end.

- [Components](#components)
- [The one design rule](#the-one-design-rule)
- [Request lifecycle](#request-lifecycle)
- [Conversations](#conversations)
- [Rate limits and budgets](#rate-limits-and-budgets)
- [Background work (Celery)](#background-work-celery)
- [Data model](#data-model)
- [Redis keys](#redis-keys)
- [Security model](#security-model)
- [Known limitations](#known-limitations)
- [Code layout](#code-layout)

## Components

```mermaid
flowchart LR
    client["Client app / OpenAI SDK<br/>Bearer vk-…"] --> api
    admin["Admin / browser<br/>X-Admin-Key · /ui"] --> api

    subgraph gateway[Gateway]
        api["FastAPI API<br/>+ web UI"]
        beat[Celery beat]
        worker[Celery workers]
    end

    api -- "provider call<br/>(streamed)" --> llm[("OpenAI · Anthropic · mock")]
    api <-- "key cache · limits<br/>spend · locks" --> redis[(Redis)]
    api <-- "config · conversations" --> pg[(Postgres)]
    api -- "usage events<br/>summary jobs" --> mq[(RabbitMQ)]
    beat -- "periodic tasks" --> mq
    mq --> worker
    worker -- "request logs · rollups" --> pg
    worker -- "summaries" --> llm
```

Every app process also exports traces to the OTel Collector (then Jaeger),
and Prometheus scrapes the API and RabbitMQ; see
[observability](observability.md#trace-pipeline).

| Component | Role | Stateful? |
|---|---|---|
| **FastAPI API** (`api`) | Auth, rate limits, budgets, provider calls, conversation history, admin API, serves the React UI at `/ui`, exposes `/metrics` | No, scale horizontally |
| **Celery worker** (`worker`) | Writes request logs, rolls up usage, syncs budgets, expires keys, summarizes long conversations | No, scale horizontally |
| **Celery beat** (`beat`) | Schedules the periodic tasks | Run **exactly one** |
| **Postgres** | Source of truth: vendors, models, tenants, keys, conversations, messages, request logs, usage rollups | Yes |
| **Redis** | Hot-path state: key cache, rate-limit counters, spend counters, conversation locks | Yes, but rebuildable |
| **RabbitMQ** | Celery broker: durable queues `default` and `llm` | Yes |
| **OTel Collector → Jaeger** | Trace pipeline and trace UI | – |
| **Prometheus → Grafana** | Metrics and the "LLM Gateway" dashboard | – |

## The one design rule

**The LLM call never goes through the queue.**

The API does auth, limits and the provider call itself and streams the answer
straight back. Putting RabbitMQ between the client and the model would add
queue latency to every request and break streaming. Celery gets only the work
that can happen after the caller has its answer:

| On the hot path (API, synchronous) | Off the hot path (Celery, asynchronous) |
|---|---|
| Virtual-key lookup (Redis cache, Postgres on a miss) | Persisting the request log row |
| Model routing, budget check, RPM/TPM check | Daily usage rollups |
| Provider call and streaming | Re-syncing month-to-date spend from Postgres |
| Loading conversation history, saving the turn | Expiring keys |
| Updating Redis counters, metrics | Summarizing long conversations |

Saving a conversation turn deliberately stays on the hot path: if a worker
saved it, the client's next turn could arrive before the worker had written
the previous one, and the model would see incomplete history. It is one small
transaction (a few ms).

## Request lifecycle

### Stateless: `POST /v1/chat/completions`

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant A as API
    participant R as Redis
    participant P as Postgres
    participant L as Provider
    participant Q as RabbitMQ
    participant W as Worker

    C->>A: POST /v1/chat/completions (Bearer vk-…)
    A->>R: GET vk:{sha256(key)}
    alt cache miss
        A->>P: SELECT virtual_keys JOIN tenants
        A->>R: SET vk:{hash} (60 s)
    end
    A->>P: resolve model -> vendor (+ pricing)
    A->>R: GET spend:{tenant}:{month} (budget check)
    A->>R: EVALSHA reserve (RPM +1, TPM +estimate)
    A->>L: streamed request (vendor key decrypted)
    L-->>A: deltas … usage
    A-->>C: JSON or SSE chunks
    A->>R: INCRBY tpm (actual - estimate), INCRBYFLOAT spend
    A->>Q: log_request(event)
    Q->>W: deliver
    W->>P: INSERT request_logs (idempotent on request_id)
```

Steps, in the order the code runs them
(`apps/inference/services.py: GatewayCall`):

1. **Authenticate**: `Authorization: Bearer vk-…`. The key is hashed
   (SHA-256) and looked up in Redis (`vk:{hash}`, 60 s TTL), falling back to
   Postgres. Inactive keys, inactive tenants and expired keys get **401**.
2. **Resolve the model**: the request's `model` is a `vendor_models.name`.
   Not in the key's `allowed_models` → **403**; unknown or vendor inactive →
   **404**. The vendor's name picks the adapter (`openai`, `anthropic`,
   `nvidia`, `groq`, `cohere`, `mock`).
3. **Budget**: month-to-date spend from Redis is compared with the tenant's
   `monthly_budget_usd` → **402** when exhausted.
4. **Rate limit**: one Lua script atomically checks and increments the
   per-minute RPM and TPM counters for the key → **429** with `Retry-After`.
   TPM reserves an *estimate* (prompt chars/4 + `max_tokens`).
5. **Call the provider**: adapters in `core/llm.py` turn every provider's
   stream into the same `Delta`/`Done` events with normalised usage
   (uncached input, output, cached, cache-write tokens).
6. **Finalize** (always runs, even if the client disconnects): replace the TPM
   estimate with the real count, add the cost to the spend counter, record
   metrics and span attributes, and publish the usage event to Celery.

Upstream errors are mapped before the response starts: upstream 429 → 429,
upstream 400/404/413/422 pass through, upstream 401/403 and 5xx → **502**
(a bad vendor key is the gateway's problem, not the caller's). For streams,
the gateway pulls the first event before sending headers, so an upstream
failure still returns a proper status code instead of a broken `200`.

### Conversation turn: `POST /v1/chat`

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant A as API
    participant R as Redis
    participant P as Postgres
    participant L as Provider
    participant Q as RabbitMQ

    C->>A: POST /v1/chat {conversation_id?, message}
    Note over A: auth, model, budget (as above)
    opt existing conversation
        A->>P: load conversation (tenant must match, else 404)
        A->>R: SET conv_lock:{id} NX EX 120 (else 409)
    end
    A->>P: load messages after summary_until_seq
    Note over A: build context: system + summary + newest history that fits + new message
    A->>R: rate-limit reserve
    A->>L: streamed request
    L-->>A: deltas
    A-->>C: SSE start / delta … (or JSON)
    A->>P: one transaction: user + assistant messages, counters
    opt history over 60 % of the window
        A->>Q: summarize_conversation (deduplicated)
    end
    A-->>C: SSE done (usage)
    A->>R: release lock (only if still ours)
```

## Conversations

A conversation is a server-side thread. The client sends only the new message;
the gateway stores every message and rebuilds the prompt each turn.

**Creating.** A turn without `conversation_id` creates a conversation, but
the row is written only after the model has answered. A failed first turn
leaves nothing behind. The new id comes back in the body, in the
`X-Conversation-Id` header and, for streams, in the first SSE event.

**Ownership.** Conversations belong to a tenant. Any key of that tenant may
continue them. Another tenant gets **404**, never 403, so it cannot tell
whether an id exists. Ids are random UUIDv4.

**One turn at a time.** Each turn holds `conv_lock:{id}` in Redis
(`SET NX EX 120`, value = request id). A concurrent turn gets **409**. The
lock is released with a compare-and-delete script, so a slow request whose
lock already expired cannot release someone else's. The row is also locked
(`SELECT … FOR UPDATE`) when the turn is saved, and `(conversation_id, seq)`
is unique, as a second line of defence.

**Context building** (`apps/conversations/services.py: build_context`):

```
budget = model.context_window - max_tokens - CONTEXT_SAFETY_MARGIN_TOKENS
         - tokens(system prompt + summary) - tokens(new message)

messages = [system prompt + summary]            # one system message, if any
         + newest history messages that fit in budget (oldest dropped first)
         + [new user message]
```

- Only messages after `summary_until_seq` are considered; older ones are
  represented by the summary.
- If trimming leaves the history starting with an assistant message, that
  message is dropped too (providers expect a user turn first).
- If the new message alone does not fit → **400**.
- The response reports `context.messages_sent`, `tokens`, `truncated` and
  `summary_used`.

Token counts are estimates (about 4 characters per token). They are used only
for budgeting the prompt and rate-limit reservations, never for billing, which
uses the provider's reported usage.

**Saving.** After a successful answer, the user and assistant messages
(`seq` n+1, n+2), `message_count` and `total_tokens` are written in one
transaction. Nothing is saved if the provider fails or the client disconnects
mid-stream; the client can simply retry the same message.

**Summarization.** When the unsummarized history exceeds
`SUMMARIZE_THRESHOLD` (default 60 %) of the model's context window, the API
queues `summarize_conversation`. A Redis flag (`summarizing:{id}`, 5 min)
ensures one job per conversation. The worker:

1. Takes every unsummarized message except the newest `SUMMARY_KEEP_RECENT`
   (default 6), folding only whole user/assistant pairs.
2. Asks the conversation's own model to merge the existing summary with
   those messages.
3. Stores the result in `conversations.summary` and advances
   `summary_until_seq`. If another run already advanced it, the result is
   discarded (optimistic check under a row lock).
4. Bills the call to the tenant as a `request_logs` row with
   `kind = 'summary'`.

Messages are never deleted by summarization. The full history stays readable
through the API and UI.

## Rate limits and budgets

| Check | Scope | Storage | Result |
|---|---|---|---|
| RPM | per virtual key, per minute | `rl:{key_id}:rpm:{minute}` | 429 + `Retry-After` |
| TPM | per virtual key, per minute | `rl:{key_id}:tpm:{minute}` | 429 + `Retry-After` |
| Monthly budget | per tenant, per calendar month (UTC) | `spend:{tenant_id}:{YYYY-MM}` | 402 |

**Algorithm.** A fixed one-minute window. The Lua script reads both counters,
rejects if either limit would be exceeded (and then increments nothing), and
otherwise increments both and sets a 120 s expiry. `Retry-After` is the
number of seconds to the next minute. After the call, the TPM counter is
corrected by `actual - estimate`, so an over-estimate gives tokens back.
Keys with neither limit skip Redis entirely.

**Spend.** The API adds each request's cost to the Redis counter
immediately. Every minute, `check_budgets` recomputes month-to-date spend from
`request_logs` (the source of truth) and overwrites the counter. If Redis
loses data, the counter is back within a minute.

## Background work (Celery)

| Task | Queue | Trigger | What it does |
|---|---|---|---|
| `usage.tasks.log_request` | `default` | every gateway request | `INSERT … ON CONFLICT (request_id) DO NOTHING` into `request_logs`; retries 5× every 5 s |
| `usage.tasks.rollup_usage` | `default` | beat, every 5 min | Rebuilds `usage_daily` for yesterday and today from `request_logs` (idempotent upsert) |
| `usage.tasks.check_budgets` | `default` | beat, every 60 s | Re-syncs `spend:*` counters from Postgres; logs tenants over budget |
| `tenants.tasks.expire_keys` | `default` | beat, hourly | Deactivates keys past `expires_at` and drops them from the cache (the API also rejects expired keys on every request) |
| `conversations.tasks.summarize_conversation` | `llm` | API, when history is long | See [Summarization](#conversations); retries 3× every 30 s |

Reliability settings (`worker.py`): `acks_late` and
`reject_on_worker_lost`, so a task is redelivered if a worker dies mid-task;
`prefetch_multiplier = 1`; JSON serialization only; results are not stored.
Tasks are idempotent, so redelivery is safe. Summaries run on their own `llm`
queue, so slow model calls never delay usage logging.

## Data model

```mermaid
erDiagram
    vendors ||--o{ vendor_tiers : has
    vendors ||--o{ vendor_models : has
    vendor_tiers ||--o{ vendor_models : groups
    tenants ||--o{ virtual_keys : owns
    tenants ||--o{ conversations : owns
    virtual_keys ||--o{ conversations : "created by"
    conversations ||--o{ messages : contains
    tenants ||--o{ request_logs : billed
    virtual_keys ||--o{ request_logs : made
    tenants ||--o{ usage_daily : "rolled up"

    vendors {
        int id PK
        string name UK "openai|anthropic|nvidia|groq|cohere|mock"
        string api_key "Fernet-encrypted"
        bool is_active
    }
    vendor_models {
        int id PK
        string name "e.g. gpt-4o-mini"
        numeric price_per_m_input_tokens
        numeric price_per_m_output_tokens
        numeric price_per_m_cached_tokens
        numeric price_per_m_cache_writes_tokens
        int context_window
    }
    tenants {
        int id PK
        string name UK
        bool is_active
        numeric monthly_budget_usd "null = unlimited"
    }
    virtual_keys {
        int id PK
        int tenant_id FK
        string key_prefix
        string key_hash UK "sha256"
        json allowed_models "null = all"
        int rpm_limit
        int tpm_limit
        timestamptz expires_at
        bool is_active
    }
    conversations {
        uuid id PK
        int tenant_id FK
        int virtual_key_id FK
        text system_prompt
        text summary
        int summary_until_seq
        int message_count
        int total_tokens
        bool is_deleted
    }
    messages {
        int id PK
        uuid conversation_id FK
        int seq "unique per conversation"
        string role
        text content
        string model_name
        int tokens
        string request_id
    }
    request_logs {
        int id PK
        string request_id UK
        string trace_id
        int tenant_id FK
        int virtual_key_id FK
        uuid conversation_id
        string model_name
        string kind "chat|summary"
        int input_tokens
        int output_tokens
        int cached_tokens
        int cache_write_tokens
        numeric cost_usd
        int latency_ms
        string status
        string error
    }
    usage_daily {
        date day
        int tenant_id FK
        int virtual_key_id FK
        string model_name
        int requests
        int errors
        int input_tokens
        int output_tokens
        int cached_tokens
        numeric cost_usd
    }
```

All tables live in the `llm_gateway` Postgres schema. Notable indexes:
`request_logs (tenant_id, created_at)`, `request_logs (conversation_id)`,
`messages (conversation_id)`, unique `messages (conversation_id, seq)`,
unique `usage_daily (day, tenant_id, virtual_key_id, model_name)`.

**Cost** = (input × input price + output × output price + cached × cached price
+ cache-write × cache-write price) / 1,000,000, using the provider's reported
usage. OpenAI reports cached tokens inside `prompt_tokens`; the adapter splits
them out so they are not billed twice.

## Redis keys

| Key | Value | TTL | Written by |
|---|---|---|---|
| `vk:{sha256(key)}` | JSON auth context (tenant, limits, budget, expiry) | 60 s (`VIRTUAL_KEY_CACHE_TTL`) | API on a cache miss; deleted on key/tenant change |
| `rl:{key_id}:rpm:{unix_minute}` | request count | 120 s | rate-limit script |
| `rl:{key_id}:tpm:{unix_minute}` | token count | 120 s | rate-limit script, reconcile |
| `spend:{tenant_id}:{YYYY-MM}` | float USD | 40 days | API (increment), `check_budgets` (resync) |
| `conv_lock:{conversation_id}` | request id holding the lock | 120 s (`CONVERSATION_LOCK_TTL`) | conversation turn |
| `summarizing:{conversation_id}` | `1` | 300 s | API (dedupe), cleared by the task |

Redis holds no data that cannot be rebuilt: the key cache refills from
Postgres, spend is re-synced within a minute, and limits and locks are
short-lived by design.

## Security model

- **Virtual keys** (`vk-` + 43 random URL-safe characters) are shown once, at
  creation. Only their SHA-256 hash is stored; `key_prefix` (first 8
  characters) identifies a key in UIs and logs.
- **Vendor API keys** are encrypted at rest with Fernet
  (`API_KEY_ENCRYPTION_KEY`) and never returned by any endpoint.
- **Admin API** (`/api/v1/admin/*`, `/api/v1/config/*`) requires
  `X-Admin-Key`, compared in constant time.
- **Revocation is immediate**: updating a key or tenant deletes the cached
  auth entries.
- **Tenant isolation**: every conversation, usage and request query is
  filtered by the caller's tenant; foreign ids return 404.
- **Traces and logs** do not record prompts or completions. SQL parameters
  and Redis arguments are stripped from spans.
- **Web UI** keeps keys in `sessionStorage` (per tab, cleared on close) and
  signs out on any 401.

## Known limitations

- **Fixed windows** allow a burst of up to 2× the limit across a minute
  boundary. A sliding window or token bucket would smooth this.
- **Budgets are checked before a request**, so the request that crosses the
  budget completes; the next one is refused.
- **Token estimates** (chars/4) are rough. They only affect TPM reservations
  (corrected afterwards) and history trimming (with a safety margin).
- **Spend re-sync** overwrites the Redis counter with Postgres, which may lag
  by the few requests still in the queue.
- **Fallback is per request and single-step.** A client names one
  `fallback_model` ([details](api.md#fallback-model)); there's no admin-set
  default, no chain, and no retry of the same model. A stream that fails
  after its first token is not retried.
- **Prometheus metrics are per API process.** Run one uvicorn process per
  container and scrape every container (see [deployment](deployment.md#scaling)).
- **Provider HTTP spans** are siblings of the `llm.call` span, not children
  (see [observability](observability.md#span-catalog)).

## Code layout

```
src/llm_gateway/
  main.py                 FastAPI app: routers, /health, /metrics, UI serving, tracing
  worker.py               Celery app, queues, beat schedule, worker tracing
  core/
    config.py             Settings (environment variables)
    db.py                 Sync/async engines (writer + reader), sessions
    redis.py              Async (API) and sync (worker) Redis clients
    security.py           Fernet encryption, virtual-key generation/hashing, admin check
    llm.py                Provider adapters (OpenAI, Anthropic, NVIDIA, Groq, Cohere, mock)
    telemetry.py          Tracing setup, Prometheus metrics, JSON logging
  apps/
    config/               Vendors, tiers, models + pricing           (admin API)
    tenants/              Tenants, virtual keys, auth dependencies  (admin API)
    inference/            /v1/chat/completions, /v1/models, GatewayCall, rate limits
    conversations/        /v1/chat, history, locks, summaries
    usage/                Request logs, rollups, budgets, /v1/me, usage APIs
alembic/                  Migrations
frontend/                 React + Vite UI (admin and tenant panels)
docker/                   Postgres init, OTel Collector, Prometheus, Grafana provisioning
tests/                    Unit tests (no Docker needed)
scripts/smoke_test.py     End-to-end check against a running stack
```
