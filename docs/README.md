# LLM Gateway documentation

| Document | Read it for |
|---|---|
| [Architecture](architecture.md) | Components, the hot-path/background split, request and conversation lifecycles, rate limits and budgets, Celery tasks, data model, Redis keys, security model, known limitations |
| [API reference](api.md) | Every endpoint with request/response examples, streaming formats, error codes. Machine-readable: [openapi.json](openapi.json) (also served live at `/openapi.json` and `/docs`) |
| [Deployment](deployment.md) | Docker Compose, configuration reference, migrations, scaling, production checklist, operations, local development, troubleshooting |
| [Observability and tracing](observability.md) | Trace pipeline, anatomy of a trace, span catalog, finding a trace from a request id, metrics and PromQL, dashboard, logs, sampling, alerts |

Quick links on a running stack: web UI http://localhost:8000/ui ·
API docs http://localhost:8000/docs · Jaeger http://localhost:16686 ·
Grafana http://localhost:3000 · RabbitMQ http://localhost:15672
