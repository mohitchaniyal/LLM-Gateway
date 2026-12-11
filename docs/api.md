# API reference

Base URL: `http://localhost:8000` (Docker Compose default). Interactive docs
are at `/docs` (Swagger) and `/redoc`; the machine-readable spec is
[`openapi.json`](openapi.json), generated from the code.

- [Authentication](#authentication)
- [Conventions](#conventions)
- [Gateway API (virtual key)](#gateway-api-virtual-key)
  - [List models](#get-v1models)
  - [OpenAI-compatible chat completions](#post-v1chatcompletions)
  - [Conversation chat](#post-v1chat)
  - [Conversations](#conversations)
  - [Self-service: me, usage, requests](#self-service)
- [Admin API (admin key)](#admin-api-admin-key)
  - [Vendors, tiers and models](#vendors-tiers-and-models)
  - [Tenants](#tenants)
  - [Virtual keys](#virtual-keys)
  - [Usage and requests](#usage-and-requests)
  - [Conversations (admin)](#conversations-admin)
- [Operational endpoints](#operational-endpoints)
- [Error reference](#error-reference)

## Authentication

| API | Header | Who has it |
|---|---|---|
| Gateway (`/v1/*`) | `Authorization: Bearer vk-…` | Tenants. Created by an admin, one or more per tenant |
| Admin (`/api/v1/*`) | `X-Admin-Key: <ADMIN_API_KEY>` | Gateway operators |

A virtual key identifies **one tenant** and carries that key's limits: allowed
models, requests per minute (RPM), tokens per minute (TPM) and an optional
expiry. The tenant carries the monthly budget.

## Conventions

- **JSON** request and response bodies; `Content-Type: application/json`.
- **Errors** always have the shape `{"detail": "..."}`. Validation errors
  (422) carry FastAPI's list of field errors in `detail`.
- **Request ids.** Every gateway call returns `X-Request-Id`. It appears in
  request logs next to the request's `trace_id`, so you can jump from a client
  error report straight to the trace ([how](observability.md#finding-a-trace)).
- **Money** is USD. Responses use decimal strings (`"0.00009500"`) where the
  value is stored as a database numeric, and numbers in live turn usage.
- **Times** are ISO 8601 with timezone. Usage `day` values are UTC dates.
- **Streaming** uses Server-Sent Events: lines of `data: <json>` separated by
  blank lines.

---

## Gateway API (virtual key)

### `GET /v1/models`

Models this key may use (all models when the key has no allow-list).

```bash
curl localhost:8000/v1/models -H "Authorization: Bearer $VK"
```

```json
{
  "object": "list",
  "data": [
    {"id": "mock-1", "object": "model", "owned_by": "mock", "context_window": 8000}
  ]
}
```

### `POST /v1/chat/completions`

Stateless and **OpenAI-compatible**: point any OpenAI SDK at
`http://<gateway>/v1` with a virtual key as the API key.

```python
from openai import OpenAI

client = OpenAI(base_url="http://localhost:8000/v1", api_key="vk-…")
reply = client.chat.completions.create(
    model="gpt-4o-mini",
    messages=[{"role": "user", "content": "Hello"}],
)
```

**Request body**

| Field | Type | Required | Notes |
|---|---|---|---|
| `model` | string | yes | A model name configured under a vendor |
| `messages` | array | yes | `{role, content}`; roles `system`, `developer` (treated as system), `user`, `assistant`. `content` is a string or OpenAI content parts (text parts are used) |
| `max_completion_tokens` / `max_tokens` | int > 0 | no | Default `DEFAULT_MAX_TOKENS` (1024) |
| `temperature` | number 0–2 | no | Omitted upstream when not set |
| `stream` | bool | no | Default `false` |

**Response** (`200`, header `X-Request-Id`)

```json
{
  "id": "chatcmpl-1f30d87eb6e1403ab2aaeb37ba1bb6bc",
  "object": "chat.completion",
  "created": 1796973523,
  "model": "mock-1",
  "choices": [
    {
      "index": 0,
      "message": {"role": "assistant", "content": "…"},
      "finish_reason": "stop"
    }
  ],
  "usage": {
    "prompt_tokens": 5,
    "completion_tokens": 16,
    "total_tokens": 21,
    "prompt_tokens_details": {"cached_tokens": 0}
  }
}
```

With `"stream": true` the response is `text/event-stream` with
`chat.completion.chunk` objects, as OpenAI sends them. The last chunk carries
`finish_reason` and `usage`, followed by `data: [DONE]`. An error after
streaming has started arrives as `data: {"error": {"message": …}}` before
`[DONE]`.

Errors: 401, 402, 403, 404 (model), 422, 429, 502. See the
[error reference](#error-reference).

### `POST /v1/chat`

One turn of a **server-side conversation**. Send only the new message; the
gateway loads the history, sends it to the model and saves both messages.
How history is trimmed and summarized is described in
[architecture](architecture.md#conversations).

**Request body**

| Field | Type | Required | Notes |
|---|---|---|---|
| `conversation_id` | UUID | no | Omit to start a new conversation |
| `model` | string | yes | Can change between turns |
| `message` | string | yes | The new user message (non-empty) |
| `system` | string | no | System prompt. Used only when creating; later turns reuse the stored one |
| `max_tokens` | int > 0 | no | Default 1024 |
| `temperature` | number 0–2 | no | |
| `stream` | bool | no | Default `false` |

**Start a conversation**

```bash
curl localhost:8000/v1/chat -H "Authorization: Bearer $VK" \
  -H 'Content-Type: application/json' \
  -d '{"model": "mock-1", "system": "You are a travel assistant",
       "message": "Planning a trip to Japan"}'
```

```json
{
  "conversation_id": "5cda1737-4a40-4012-b830-9aad3f4540b8",
  "request_id": "41144db7507b44f4b757f0977c4101c4",
  "model": "mock-1",
  "message": {"role": "assistant", "content": "…"},
  "finish_reason": "stop",
  "usage": {"input_tokens": 22, "output_tokens": 21, "cached_tokens": 0, "cost_usd": 6.4e-05},
  "context": {"messages_sent": 0, "tokens": 22, "truncated": false, "summary_used": false}
}
```

Headers: `X-Request-Id`, `X-Conversation-Id`.

**Continue it**: send the id and the next message.

```bash
curl localhost:8000/v1/chat -H "Authorization: Bearer $VK" \
  -H 'Content-Type: application/json' \
  -d '{"model": "mock-1", "conversation_id": "5cda1737-…", "message": "What about food?"}'
```

| `context` field | Meaning |
|---|---|
| `messages_sent` | Earlier messages included in this prompt |
| `tokens` | Estimated prompt tokens (history + system + new message) |
| `truncated` | `true` when older messages were left out to fit the context window |
| `summary_used` | `true` when a running summary of older messages was included |

`usage.input_tokens` excludes cached tokens (`cached_tokens` is reported
separately); `cost_usd` uses the model's configured prices.

**Streaming** (`"stream": true`): SSE events, one JSON object per `data:` line.

```text
data: {"type": "start", "conversation_id": "5cda1737-…", "request_id": "8b8c0d48…", "context": {"messages_sent": 2, "tokens": 56, "truncated": false, "summary_used": false}}

data: {"type": "delta", "text": "[mock:mock-1] "}

data: {"type": "delta", "text": "I "}

…

data: {"type": "done", "finish_reason": "stop", "usage": {"input_tokens": 57, "output_tokens": 19, "cached_tokens": 0, "cost_usd": 9.5e-05}}
```

| Event | When | Fields |
|---|---|---|
| `start` | First. Carries the id for new conversations | `conversation_id`, `request_id`, `context` |
| `delta` | Zero or more | `text` |
| `done` | Last, after the turn is saved | `finish_reason`, `usage` |
| `error` | Instead of `done` if the provider fails mid-stream | `message`. Nothing was saved |

**Turn guarantees**

- A failed turn (provider error, client disconnect) **saves nothing**; retry
  the same message.
- Only one turn per conversation runs at a time; a concurrent one gets
  **409**.
- Another tenant's `conversation_id` returns **404**.

Errors: 400 (message too long for the model), 401, 402, 403, 404, 409, 422,
429, 502.

### Conversations

All are scoped to the key's tenant.

| Method & path | Description | Response |
|---|---|---|
| `GET /v1/conversations?limit=20&offset=0` | Most recently updated first (`limit` 1–100) | `Conversation[]` |
| `GET /v1/conversations/{id}` | One conversation | `Conversation` |
| `GET /v1/conversations/{id}/messages` | Full history in order (summarized messages included) | `Message[]` |
| `DELETE /v1/conversations/{id}` | Soft delete; it then returns 404 everywhere | `204` |

```json
// Conversation
{
  "id": "5cda1737-4a40-4012-b830-9aad3f4540b8",
  "virtual_key_id": 18,
  "system_prompt": "You are a travel assistant",
  "summary": null,
  "message_count": 4,
  "total_tokens": 67,
  "created_at": "2026-12-11T07:18:42.9+00:00",
  "updated_at": "2026-12-11T07:18:43.1+00:00"
}

// Message
{
  "seq": 2,
  "role": "assistant",
  "content": "…",
  "model_name": "mock-1",
  "tokens": 21,
  "request_id": "41144db7507b44f4b757f0977c4101c4",
  "created_at": "2026-12-11T07:18:42.9+00:00"
}
```

### Self-service

| Method & path | Description |
|---|---|
| `GET /v1/me` | The key's tenant, limits and month-to-date spend |
| `GET /v1/usage?start=YYYY-MM-DD&end=YYYY-MM-DD` | Daily usage for the tenant (default: last 30 days). From the rollup, refreshed every 5 minutes |
| `GET /v1/requests?limit=50` | The tenant's most recent requests (`limit` ≤ 200) |

```json
// GET /v1/me
{
  "tenant_id": 5,
  "tenant_name": "acme",
  "key_id": 18,
  "key_prefix": "vk-eAgDN",
  "allowed_models": null,
  "rpm_limit": 60,
  "tpm_limit": 100000,
  "monthly_budget_usd": null,
  "spent_this_month_usd": 0.000917,
  "expires_at": null
}
```

`UsageRow` and `RequestLog` are described under
[Usage and requests](#usage-and-requests).

---

## Admin API (admin key)

All paths are under `/api/v1` and need `X-Admin-Key`.

### Vendors, tiers and models

A **vendor** is a provider account. Its `name` selects the adapter:
`openai`, `anthropic`, or `mock` (an echo provider for testing; no key
needed). **Tiers** group models (e.g. `default`, `premium`). **Models** carry
prices in USD per million tokens and a context window. The `model` that
clients send is the model's `name`.

| Method & path | Body | Response |
|---|---|---|
| `POST /config/vendors` | `{name, api_key, is_active}` | `201` Vendor. 409 if the name exists |
| `GET /config/vendors` | | Vendor[] (with tiers and models) |
| `GET /config/vendors/{vendor_id}` | | Vendor |
| `DELETE /config/vendors/{vendor_id}` | | Vendor. **Hard delete**, with its tiers and models |
| `POST /config/vendors/{vendor_id}/vendor-tiers` | `{name}` | `201` Tier |
| `GET /config/vendors/{vendor_id}/vendor-tiers` | | Tier[] |
| `POST /config/vendors/{vendor_id}/vendor-tiers/{tier_id}/models` | ModelIn | `201` Model |
| `GET /config/vendors/{vendor_id}/models` | | Model[] |

```bash
A="X-Admin-Key: $ADMIN_API_KEY"
curl -X POST localhost:8000/api/v1/config/vendors -H "$A" -H 'Content-Type: application/json' \
  -d '{"name": "openai", "api_key": "sk-…", "is_active": true}'
curl -X POST localhost:8000/api/v1/config/vendors/1/vendor-tiers -H "$A" -H 'Content-Type: application/json' \
  -d '{"name": "default"}'
curl -X POST localhost:8000/api/v1/config/vendors/1/vendor-tiers/1/models -H "$A" -H 'Content-Type: application/json' \
  -d '{"name": "gpt-4o-mini", "price_per_m_input_tokens": 0.15, "price_per_m_output_tokens": 0.6,
       "price_per_m_cached_tokens": 0.075, "price_per_m_cache_writes_tokens": 0, "context_window": 128000}'
```

`ModelIn`: `name`, `price_per_m_input_tokens`, `price_per_m_output_tokens`,
`price_per_m_cached_tokens`, `price_per_m_cache_writes_tokens` (all
required, decimals), `context_window` (default 128000).

The vendor's API key is encrypted at rest and **never returned**. Vendor
responses contain `id`, `name`, `is_active`, `tiers` and `models` only.

### Tenants

| Method & path | Body | Response |
|---|---|---|
| `POST /admin/tenants` | `{name, monthly_budget_usd?}` | `201` Tenant. 409 if the name exists |
| `GET /admin/tenants` | | Tenant[] |
| `GET /admin/tenants/{tenant_id}` | | Tenant |
| `PATCH /admin/tenants/{tenant_id}` | any of `{name, is_active, monthly_budget_usd}` | Tenant |

```json
{"id": 5, "name": "acme", "is_active": true, "monthly_budget_usd": "50", "created_at": "…"}
```

`monthly_budget_usd: null` means no budget. Deactivating a tenant stops
**all** of its keys immediately (their cache entries are dropped).

### Virtual keys

| Method & path | Body | Response |
|---|---|---|
| `POST /admin/tenants/{tenant_id}/keys` | VirtualKeyIn | `201` VirtualKeyCreated (includes `key` **once**) |
| `GET /admin/tenants/{tenant_id}/keys` | | VirtualKey[] (never the key or its hash) |
| `PATCH /admin/keys/{key_id}` | any of VirtualKeyIn's fields, plus `is_active` | VirtualKey |
| `DELETE /admin/keys/{key_id}` | | VirtualKey with `is_active: false` (revoke; reversible with PATCH) |

`VirtualKeyIn`:

| Field | Type | Default | Notes |
|---|---|---|---|
| `name` | string | required | A label |
| `allowed_models` | string[] \| null | `null` | `null` = all models |
| `rpm_limit` | int > 0 \| null | `null` | Requests per minute for this key |
| `tpm_limit` | int > 0 \| null | `null` | Tokens per minute for this key |
| `expires_at` | datetime \| null | `null` | After this the key gets 401 |

```json
// 201 Created: store "key" now, it cannot be retrieved again
{
  "id": 18,
  "tenant_id": 5,
  "name": "docs",
  "key_prefix": "vk-eAgDN",
  "allowed_models": null,
  "rpm_limit": 60,
  "tpm_limit": 100000,
  "expires_at": null,
  "is_active": true,
  "created_at": "2026-12-11T07:18:42.742283Z",
  "key": "vk-eAgDN…"
}
```

Changes take effect on the next request (the auth cache entry is deleted).

### Usage and requests

| Method & path | Description |
|---|---|
| `GET /admin/usage?start&end` | Daily usage for **all** tenants (default last 30 days) |
| `GET /admin/tenants/{tenant_id}/usage?start&end` | Daily usage for one tenant |
| `GET /admin/tenants/{tenant_id}/requests?limit=50` | Most recent raw request logs (`limit` ≤ 500) |

```json
// UsageRow: one per (UTC day, tenant, key, model); refreshed every 5 minutes
{
  "day": "2026-12-11", "tenant_id": 5, "virtual_key_id": 18, "model_name": "mock-1",
  "requests": 8, "errors": 0, "input_tokens": 163, "output_tokens": 137,
  "cached_tokens": 0, "cost_usd": "0.00044000"
}

// RequestLog: one per gateway call (and per summary); written within ~1 s
{
  "request_id": "8b8c0d48dae048a7bcca5a8144895f9f",
  "trace_id": "180d5181973de0ff8bf09867be6da52d",
  "virtual_key_id": 18,
  "conversation_id": "5cda1737-4a40-4012-b830-9aad3f4540b8",
  "model_name": "mock-1",
  "kind": "chat",
  "input_tokens": 57, "output_tokens": 19, "cached_tokens": 0,
  "cost_usd": "0.00009500",
  "latency_ms": 160,
  "status": "success",
  "error": null,
  "created_at": "2026-12-11T07:18:43.156768+00:00"
}
```

`kind` is `chat` for client requests and `summary` for conversation
summaries the gateway made (billed to the same tenant). `status` is
`success` or `error`; `error` holds the upstream status and message.

### Conversations (admin)

| Method & path | Description |
|---|---|
| `GET /admin/tenants/{tenant_id}/conversations?limit=50&offset=0` | A tenant's conversations |
| `GET /admin/conversations/{conversation_id}/messages` | Full history of any conversation |

---

## Operational endpoints

| Path | Description |
|---|---|
| `GET /health` | `{"status": "ok"}` when the API can reach Redis. Used by the container health check |
| `GET /metrics` | Prometheus metrics ([catalog](observability.md#metrics)) |
| `GET /docs`, `/redoc`, `/openapi.json` | API docs and spec |
| `GET /ui/…` | The web UI (admin and tenant panels). `/` redirects here |

## Error reference

| Status | When | Retry? |
|---|---|---|
| **400** | Conversation message plus `max_tokens` cannot fit the model's context window; upstream rejected the request as invalid | No, change the request |
| **401** | Missing, unknown, revoked or expired virtual key; tenant deactivated; wrong admin key | No |
| **402** | Tenant's monthly budget is used up | After the budget is raised or the month rolls over |
| **403** | Model not in the key's `allowed_models` | No |
| **404** | Unknown model; conversation not found, deleted or owned by another tenant; unknown admin resource | No |
| **409** | Another turn is in progress for this conversation; creating a duplicate tenant or vendor name | Yes, once the other turn finishes |
| **422** | Request body or parameters failed validation | No |
| **429** | Key's RPM or TPM limit (`detail` says which; `Retry-After` gives seconds to the next window), or the upstream provider rate-limited the gateway | Yes, after `Retry-After` |
| **502** | Upstream provider failed (5xx), timed out, or rejected the gateway's vendor key (401/403) | Yes, with backoff |
| **500** | Unexpected gateway error (logged with its trace id) | Yes, with backoff |
