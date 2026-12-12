# Observability and tracing

The gateway produces three signals, all tied together by the trace id:

| Signal | How | Where to look |
|---|---|---|
| **Traces** | OpenTelemetry SDK → OTLP/HTTP → OTel Collector → Jaeger | http://localhost:16686 |
| **Metrics** | Prometheus client on the API's `/metrics` (plus RabbitMQ) | http://localhost:9090, Grafana http://localhost:3000 |
| **Logs** | JSON lines on stdout with `trace_id` / `span_id` | `docker compose logs api worker` |
| **Request logs** | One `request_logs` row per call, with `request_id`, `trace_id`, tokens, cost, latency | Admin panel → tenant → Requests; `/v1/requests` |

- [Trace pipeline](#trace-pipeline)
- [Anatomy of a trace](#anatomy-of-a-trace)
- [Span catalog](#span-catalog)
- [Propagation into Celery](#propagation-into-celery)
- [Finding a trace](#finding-a-trace)
- [Metrics](#metrics)
- [Grafana dashboard](#grafana-dashboard)
- [Logs](#logs)
- [Configuration and sampling](#configuration-and-sampling)
- [Privacy](#privacy)
- [Suggested alerts](#suggested-alerts)
- [Troubleshooting](#troubleshooting)

## Trace pipeline

```mermaid
flowchart LR
    client[Client] -- "optional traceparent header" --> api
    subgraph api[API process  service: llm-gateway]
        fastapi[FastAPI instrumentation] --> app[gateway spans<br/>llm.call, conversation.*]
        app --> libs[httpx · Redis · SQLAlchemy · Celery publish]
    end
    subgraph worker[Worker process  service: llm-gateway-worker]
        crun[Celery run span] --> wlibs[SQLAlchemy · Redis · httpx]
    end
    api -- "trace context in task headers" --> mq[(RabbitMQ)] --> worker
    api -- "OTLP/HTTP :4318" --> col[OTel Collector<br/>batch]
    worker -- "OTLP/HTTP :4318" --> col
    col -- "OTLP/gRPC :4317" --> jaeger[Jaeger]
```

- Setup lives in `core/telemetry.py: setup_tracing`. The API calls it at
  import; each Celery worker *process* calls it after fork
  (`worker_process_init`), because tracer state does not survive a fork.
- Instrumented libraries: FastAPI (server spans), httpx (provider calls),
  Redis (every command), SQLAlchemy (every statement, per engine), Celery
  (publish in the API, run in the worker).
- Spans are exported in batches (`BatchSpanProcessor`), so a trace appears
  in Jaeger about 5 seconds after the request.
- If a client sends a W3C `traceparent` header, the gateway continues that
  trace, so the gateway's spans appear inside the client's own trace.

## Anatomy of a trace

A real streamed conversation turn (`POST /v1/chat`, second turn), as Jaeger
shows it:

```
POST /v1/chat                                   llm-gateway         160.9 ms
├─ GET                       (Redis: vk:{hash} auth cache)            0.5 ms
├─ SELECT vendor_models …    (resolve model + vendor)                 3.7 ms
├─ SELECT conversations …    (ownership check)                        0.6 ms
├─ SET                       (Redis: conv_lock NX EX)                 0.3 ms
├─ conversation.load_history                                          2.1 ms
│  └─ SELECT messages …      (history after the summary)              0.9 ms
├─ llm.call                  (provider stream)                      130.7 ms
├─ INCRBYFLOAT, EXPIRE       (Redis: spend counter)                   0.9 ms
├─ apply_async/…log_request  (publish usage event)                    0.6 ms
│  └─ run/…log_request                          llm-gateway-worker    6.5 ms
│     └─ INSERT INTO request_logs …                                   1.0 ms
├─ conversation.save_turn                                            17.6 ms
│  ├─ SELECT conversations … FOR UPDATE                               2.1 ms
│  ├─ INSERT INTO messages …                                          1.7 ms
│  └─ UPDATE conversations …                                          6.7 ms
└─ EVAL                      (Redis: release conv_lock)               0.6 ms
```

What it tells you at a glance: almost all of the time is the provider
(`llm.call`); the gateway's own overhead is a handful of sub-millisecond Redis
calls and small queries; the usage log was written by the worker in the same
trace, in a different process.

A stateless `POST /v1/chat/completions` looks the same without the
`conversation.*` spans and the lock. A cache-missed auth adds a
`SELECT virtual_keys JOIN tenants` and a Redis `SET`; a rate-limited key adds
an `EVALSHA` (the RPM/TPM script) and an `INCRBY` (TPM correction).

## Span catalog

Gateway-specific spans and attributes (library spans follow OpenTelemetry
semantic conventions):

| Span | Process | Attributes |
|---|---|---|
| `POST /v1/…` (server span) | API | `http.*`, plus `tenant.id`, `tenant.name`, `virtual_key.id` (set by auth), `llm.model` (the model that answered), `llm.fallback_model` and `llm.fallback_from` when a fallback is requested / used |
| `llm.call` | API | `llm.vendor`, `llm.model`, `llm.request.max_tokens`, `llm.request.messages`, `tenant.id`, `gateway.request_id`, and after completion `llm.tokens.input`, `llm.tokens.output`, `llm.tokens.cached`, `llm.cost_usd`. Status `ERROR` with the upstream message on failure. A request that falls back has two `llm.call` spans: the failed one and the fallback's |
| `conversation.load_history` | API | `conversation.id` (or `new`), `conversation.turn`, `context.messages_sent`, `context.tokens`, `context.truncated`, `context.summary_used` |
| `conversation.save_turn` | API | – (contains the insert/update statements) |
| `apply_async/<task>` | API | `celery.action`, `celery.task_name`, `messaging.destination` (queue), `messaging.message.id` |
| `run/<task>` | Worker | `celery.task_name`, `celery.state` (`SUCCESS`/`FAILURE`/`RETRY`), `celery.hostname`, `messaging.message.id`; child of `apply_async` |
| `SELECT/INSERT/UPDATE …` | both | `db.statement` (parameters are **not** recorded) |
| Redis command (`GET`, `SET`, `EVALSHA`, …) | both | `db.statement` with arguments replaced by `?` |
| `POST` (httpx) | API, worker | URL and status code of the actual provider request (not headers) |

Notes:

- `llm.call` covers the whole provider stream, from request to last token.
  For streamed responses this includes the time the client takes to read the
  stream.
- The provider's HTTP span (httpx `POST`) is a **sibling** of `llm.call`, not a
  child: `llm.call` is not made the active span across the generator's
  `yield`s, which avoids context-detach errors when a client disconnects.
- ASGI `http send`/`http receive` spans are turned off: a streamed reply
  would otherwise add one span per chunk.
- `/health`, `/metrics` and `/ui` requests are not traced.

## Propagation into Celery

The usage event and summary jobs cross a process boundary through RabbitMQ:

1. In the API, `CeleryInstrumentor` wraps `apply_async` in an
   `apply_async/<task>` span and writes its context into the task message
   headers. Publishing runs in a thread (`asyncio.to_thread`), which copies
   the current context, so the span is parented to the request.
2. In the worker, the same instrumentor reads the headers and starts
   `run/<task>` as a child of `apply_async`.
3. Everything the task does (SQL, Redis, the summary's provider call) nests
   under `run/<task>`, in service `llm-gateway-worker`.

Summary jobs are started from a conversation turn, so the summary's provider
call shows up in the trace of the turn that triggered it.

## Finding a trace

**From a client error report.** Every gateway response carries
`X-Request-Id` (and conversation turns return `request_id` in the body).

1. Look the request up: admin panel → tenant → **Requests**, or
   `GET /api/v1/admin/tenants/{id}/requests`, or as the tenant
   `GET /v1/requests`. Each row has the `trace_id`; the UI links straight
   to Jaeger.
2. Or search Jaeger directly: service `llm-gateway`, **Tags**
   `gateway.request_id=<X-Request-Id>`.

**Other useful Jaeger searches** (service `llm-gateway`):

| Question | Tags |
|---|---|
| All requests of a tenant | `tenant.id=5` |
| Every turn of a conversation | `conversation.id=<uuid>` |
| Failed provider calls | `error=true`, operation `llm.call` |
| Slow requests | Min duration `5s`, operation `POST /v1/chat` |
| Turns that hit the context limit | `context.truncated=true` |
| Background summaries | service `llm-gateway-worker`, operation `run/llm_gateway.apps.conversations.tasks.summarize_conversation` |

**From a log line.** Every JSON log line written inside a request or task
includes `trace_id`; paste it into Jaeger's search box.

**From SQL.**

```sql
SELECT request_id, trace_id, status, error, latency_ms
FROM request_logs
WHERE tenant_id = 5 AND status = 'error'
ORDER BY created_at DESC LIMIT 20;
```

## Metrics

Exposed by each API process at `/metrics` (`core/telemetry.py`).

| Metric | Type | Labels | Meaning |
|---|---|---|---|
| `llm_requests_total` | counter | `tenant`, `model`, `status` (`success`/`error`) | Provider calls completed |
| `llm_tokens_total` | counter | `tenant`, `model`, `type` (`input`/`output`/`cached`) | Tokens processed |
| `llm_cost_usd_total` | counter | `tenant`, `model` | Cost in USD |
| `llm_latency_seconds` | histogram | `model` | Provider call duration (buckets 0.25 s … 120 s) |
| `rate_limit_rejections_total` | counter | `tenant`, `reason` (`rpm`/`tpm`/`budget`) | Requests refused with 429 or 402 |
| `conversation_turns_total` | counter | `tenant`, `model` | Saved conversation turns |
| `context_tokens` | histogram | – | Estimated prompt tokens per conversation turn |
| `llm_fallbacks_total` | counter | `tenant`, `from_model`, `to_model` | Requests answered by the `fallback_model` after the primary failed |
| `conversation_lock_conflicts_total` | counter | – | Turns refused with 409 |
| `process_*`, `python_gc_*` | various | – | Process and runtime metrics from the Prometheus client |

RabbitMQ metrics are scraped from its built-in plugin (`rabbitmq:15692`,
per-object endpoint), e.g. `rabbitmq_queue_messages{queue="default"}`.

Label cardinality: `tenant` and `model` labels grow with the number of
tenants and models. That is fine for hundreds of tenants; for many thousands,
drop the `tenant` label and use the `request_logs` table for per-tenant
numbers.

**Useful PromQL**

```promql
# Requests per second by model
sum by (model) (rate(llm_requests_total[5m]))

# Error ratio
sum(rate(llm_requests_total{status="error"}[5m])) / sum(rate(llm_requests_total[5m]))

# p95 provider latency by model
histogram_quantile(0.95, sum by (le, model) (rate(llm_latency_seconds_bucket[5m])))

# Spend per tenant over the last 24 h
sum by (tenant) (increase(llm_cost_usd_total[24h]))

# Rate-limit pressure
sum by (tenant, reason) (rate(rate_limit_rejections_total[5m]))

# Celery backlog
sum by (queue) (rabbitmq_queue_messages{queue=~"default|llm"})
```

Counters reset when an API process restarts; `rate()` and `increase()`
handle that. For exact billing use `request_logs` / `usage_daily`, not
Prometheus.

## Grafana dashboard

Grafana is provisioned with Prometheus and Jaeger data sources and the
**LLM Gateway** dashboard (`docker/grafana/dashboards/llm-gateway.json`):

| Panel | Query basis |
|---|---|
| Requests / s by model | `llm_requests_total` |
| Error rate | `llm_requests_total{status="error"}` share |
| Latency p50 / p95 by model | `llm_latency_seconds` |
| Tokens / s by type | `llm_tokens_total` |
| Cost by tenant, last 24 h | `llm_cost_usd_total` |
| Rate-limit / budget rejections | `rate_limit_rejections_total` |
| Conversation turns / s | `conversation_turns_total` |
| Context tokens per turn (p95) | `context_tokens` |
| Celery queue depth | `rabbitmq_queue_messages` |
| Conversation lock conflicts | `conversation_lock_conflicts_total` |

Edit the JSON file to change the dashboard; Grafana reloads provisioned
dashboards automatically.

## Logs

The API and workers log one JSON object per line to stdout:

```json
{"ts": "2026-12-11 06:45:01,153", "level": "INFO", "logger": "llm_gateway.apps.conversations.tasks",
 "msg": "summarized 2 messages", "trace_id": "b4f5813c638f4434186d9674ba7bd3c9",
 "span_id": "7f96fac46be508d1", "conversation_id": "5cda1737-…"}
```

- `trace_id` and `span_id` are added whenever a span is active.
- `request_id`, `tenant_id` and `conversation_id` are added when the code
  passes them (`log.info(..., extra={...})`).
- Uvicorn's access log and the Celery main process ("Task … received")
  keep their own plain formats; everything logged inside a task, including
  Celery's "Task … succeeded" lines, is JSON.
- Ship stdout to Loki, Elasticsearch or CloudWatch; correlate with traces by
  `trace_id`.

## Configuration and sampling

| Variable | Default | Effect |
|---|---|---|
| `OTEL_ENABLED` | `true` | `false` disables tracing setup entirely |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | `http://localhost:4318` | Collector's OTLP/HTTP endpoint (`/v1/traces` is appended) |
| `OTEL_SERVICE_NAME` | `llm-gateway` | API service name; workers use `<name>-worker` |
| `LOG_LEVEL` | `INFO` | Log level |

### Sampling

Every trace is kept by default (parent-based, always on). The SDK reads the
standard OpenTelemetry variables, so sampling needs no code change:

```bash
OTEL_TRACES_SAMPLER=parentbased_traceidratio
OTEL_TRACES_SAMPLER_ARG=0.1          # keep 10 % of new traces
```

Parent-based sampling keeps a trace whole: the worker follows the API's
decision through the task headers. Request logs, metrics and costs are
unaffected by sampling; only traces are dropped.

The Compose collector forwards everything to Jaeger. In production, consider
the collector's `tail_sampling` processor to keep all errors and slow
requests while sampling the rest.

### Sending traces elsewhere

Point the collector's exporter (`docker/otel-collector.yaml`) at any OTLP
backend (Grafana Tempo, Honeycomb, Datadog, Elastic…), or set
`OTEL_EXPORTER_OTLP_ENDPOINT` straight to the backend and skip the
collector.

## Privacy

- **Prompts and completions are never put in spans, metrics or logs.** They
  exist only in `messages` (conversations) and in the provider call itself.
- SQL spans record statements without parameters; Redis spans replace
  arguments with `?`, so key names, counters and lock owners are not
  recorded.
- Virtual keys never appear anywhere; spans carry `virtual_key.id` and logs
  may carry the 8-character `key_prefix`.
- Vendor API keys are decrypted only in memory for the provider request;
  the httpx span records the URL, not headers.

## Suggested alerts

| Alert | Expression (PromQL) | Why |
|---|---|---|
| High error rate | error ratio > 5 % for 10 min | Provider outage or bad vendor key |
| Slow provider | p95 `llm_latency_seconds` > 30 s for 10 min | Degraded provider |
| Queue backlog | `rabbitmq_queue_messages{queue="default"} > 1000` for 5 min | Workers down or too few: request logs and spend lag |
| Budget pressure | `increase(rate_limit_rejections_total{reason="budget"}[1h]) > 0` | A tenant ran out of budget |
| Rate-limit spikes | `rate(rate_limit_rejections_total{reason=~"rpm|tpm"}[5m]) > 1` | A client is misbehaving or its limits are too low |
| API down | `up{job="llm-gateway"} == 0` | Scrape failing |

## Troubleshooting

| Symptom | Check |
|---|---|
| No traces at all | `OTEL_ENABLED` is not `false`; `docker compose logs otel-collector`; wait ~5 s for the batch export |
| API traces but no worker spans | Workers started with tracing? (`run/…` spans need `worker_process_init`); worker can reach the collector |
| Worker spans in a separate trace | Task was published outside a request (e.g. from beat): expected, beat tasks start their own traces |
| No SQL spans | Engines are instrumented only when tracing is on at engine creation (`instrument_engine`) |
| Grafana panels empty | Prometheus targets at http://localhost:9090/targets are `UP`; send some traffic first |
| Queue depth panel empty | RabbitMQ is scraped at `/metrics/per-object` (see `docker/prometheus.yml`) |
