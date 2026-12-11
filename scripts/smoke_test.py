"""End-to-end smoke test against a running stack (docker compose up).
Uses the built-in `mock` vendor, so no real LLM key is needed.

    uv run --env-file .env python scripts/smoke_test.py
"""

import json
import os
import sys
import time
import uuid

import httpx

BASE = os.environ.get("GATEWAY_URL", "http://localhost:8000")
ADMIN = {"X-Admin-Key": os.environ["ADMIN_API_KEY"]}
RUN = uuid.uuid4().hex[:6]


def check(cond: bool, label: str) -> None:
    print(("PASS " if cond else "FAIL ") + label)
    if not cond:
        sys.exit(1)


c = httpx.Client(base_url=BASE, timeout=30)

# ---- admin setup: vendor -> tier -> model, tenant -> key
r = c.post("/api/v1/config/vendors", json={"name": "mock", "api_key": "x",
           "is_active": True}, headers=ADMIN)
if r.status_code == 409:
    vendor = next(v for v in c.get("/api/v1/config/vendors",
                                   headers=ADMIN).json() if v["name"] == "mock")
else:
    vendor = r.json()
check("api_key" not in vendor, "vendor response hides the provider key")
vid = vendor["id"]
tiers = c.get(f"/api/v1/config/vendors/{vid}/vendor-tiers", headers=ADMIN)
tier = (
    tiers.json()[0]
    if tiers.json()
    else c.post(f"/api/v1/config/vendors/{vid}/vendor-tiers",
                json={"name": "default"}, headers=ADMIN).json()
)
c.post(
    f"/api/v1/config/vendors/{vid}/vendor-tiers/{tier['id']}/models",
    json={"name": "mock-1", "price_per_m_input_tokens": 1,
          "price_per_m_output_tokens": 2, "price_per_m_cached_tokens": 0.5,
          "price_per_m_cache_writes_tokens": 1.25, "context_window": 8000},
    headers=ADMIN,
)
check(c.post("/api/v1/admin/tenants", json={"name": "x"}).status_code == 401,
      "admin API rejects missing admin key")

t1 = c.post("/api/v1/admin/tenants", json={"name": f"acme-{RUN}"},
            headers=ADMIN).json()
t2 = c.post("/api/v1/admin/tenants", json={"name": f"globex-{RUN}"},
            headers=ADMIN).json()
k1 = c.post(f"/api/v1/admin/tenants/{t1['id']}/keys",
            json={"name": "app", "rpm_limit": 8}, headers=ADMIN).json()
k2 = c.post(f"/api/v1/admin/tenants/{t2['id']}/keys",
            json={"name": "app", "allowed_models": ["gpt-4o"]},
            headers=ADMIN).json()
check(k1["key"].startswith("vk-"), "virtual key created and returned once")
H1 = {"Authorization": f"Bearer {k1['key']}"}
H2 = {"Authorization": f"Bearer {k2['key']}"}

# ---- auth
check(c.get("/v1/models", headers={"Authorization": "Bearer vk-bad"})
      .status_code == 401, "bad key -> 401")
check(any(m["id"] == "mock-1" for m in c.get("/v1/models", headers=H1)
          .json()["data"]), "/v1/models lists mock-1")
check(c.post("/v1/chat", json={"model": "mock-1", "message": "hi"},
             headers=H2).status_code == 403, "model not in allow-list -> 403")

# ---- conversation: turn 1 creates, turn 2 continues with history
r1 = c.post("/v1/chat", json={"model": "mock-1", "message": "My name is Sam",
            "system": "Be brief"}, headers=H1)
check(r1.status_code == 200, f"turn 1 ok ({r1.status_code})")
cid = r1.json()["conversation_id"]
check(r1.headers["x-conversation-id"] == cid, "X-Conversation-Id header")
r2 = c.post("/v1/chat", json={"model": "mock-1", "conversation_id": cid,
            "message": "What's my name?"}, headers=H1).json()
check(r2["context"]["messages_sent"] == 2,
      f"turn 2 sent prior history ({r2['context']})")
check("4 message(s)" in r2["message"]["content"],
      "model saw system + 2 history + new message")

# ---- streaming turn
events = []
with c.stream("POST", "/v1/chat", json={"model": "mock-1",
              "conversation_id": cid, "message": "stream it",
              "stream": True}, headers=H1) as resp:
    for line in resp.iter_lines():
        if line.startswith("data: "):
            events.append(json.loads(line[6:]))
types = [e["type"] for e in events]
check(types[0] == "start" and types[-1] == "done" and "delta" in types,
      f"stream events start/delta/done ({types[0]}..{types[-1]})")
msgs = c.get(f"/v1/conversations/{cid}/messages", headers=H1).json()
check(len(msgs) == 6 and [m["seq"] for m in msgs] == list(range(1, 7)),
      "6 messages saved in order")

# ---- tenant isolation
check(c.get(f"/v1/conversations/{cid}", headers=H2).status_code == 404,
      "other tenant gets 404 for the conversation")
check(c.post("/v1/chat", json={"model": "mock-1", "conversation_id": cid,
             "message": "x"}, headers=H2).status_code in (403, 404),
      "other tenant cannot continue the conversation")

# ---- OpenAI-compatible stateless endpoint
oa = c.post("/v1/chat/completions", json={"model": "mock-1", "messages": [
    {"role": "user", "content": "hello"}]}, headers=H1).json()
check(oa["object"] == "chat.completion" and oa["usage"]["total_tokens"] > 0,
      "/v1/chat/completions (OpenAI format)")

# ---- rate limit (rpm_limit=8; 5 requests used so far)
codes = [c.post("/v1/chat/completions", json={"model": "mock-1", "messages": [
    {"role": "user", "content": "x"}]}, headers=H1).status_code
    for _ in range(5)]
check(429 in codes, f"rate limit returns 429 ({codes})")

# ---- async usage logging via RabbitMQ -> Celery -> Postgres
time.sleep(3)
logs = c.get(f"/api/v1/admin/tenants/{t1['id']}/requests",
             headers=ADMIN).json()
check(len(logs) >= 5 and all(r["trace_id"] for r in logs),
      f"Celery wrote {len(logs)} request logs with trace ids")
check(float(logs[0]["cost_usd"]) > 0, "cost computed from model pricing")

metrics = c.get("/metrics").text
check("llm_requests_total{" in metrics and "rate_limit_rejections_total{"
      in metrics, "Prometheus metrics exposed")
print(f"\nAll checks passed. Trace: http://localhost:16686/trace/"
      f"{logs[0]['trace_id']}")
