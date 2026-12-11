"""Tenant self-service endpoints, admin usage, and serving the built UI."""

from datetime import date

import pytest
from conftest import ADMIN_HEADERS, bearer

from llm_gateway.apps.usage.models import UsageDaily
from llm_gateway.apps.usage.services import spend_key
from llm_gateway.main import UI_DIR


async def test_me_shows_limits_and_spend(client, mock_model, make_key, redis):
    raw, tenant, vkey = await make_key(
        budget=20, rpm_limit=30, allowed_models=["mock-1"]
    )
    await redis.set(spend_key(tenant.id), 2.5)
    r = await client.get("/v1/me", headers=bearer(raw))
    assert r.status_code == 200
    me = r.json()
    assert me["tenant_name"] == tenant.name
    assert me["key_prefix"] == vkey.key_prefix
    assert me["rpm_limit"] == 30
    assert me["allowed_models"] == ["mock-1"]
    assert me["monthly_budget_usd"] == 20
    assert me["spent_this_month_usd"] == 2.5
    assert "key_hash" not in me


async def test_usage_is_scoped_to_own_tenant(
    client, session, mock_model, make_key
):
    raw1, t1, k1 = await make_key()
    raw2, t2, k2 = await make_key()
    for t, k in ((t1, k1), (t2, k2)):
        session.add(
            UsageDaily(
                day=date.today(),
                tenant_id=t.id,
                virtual_key_id=k.id,
                model_name="mock-1",
                requests=3,
                cost_usd=0.5,
            )
        )
    await session.commit()

    mine = (await client.get("/v1/usage", headers=bearer(raw1))).json()
    assert [r["tenant_id"] for r in mine] == [t1.id]

    everyone = (
        await client.get("/api/v1/admin/usage", headers=ADMIN_HEADERS)
    ).json()
    assert {r["tenant_id"] for r in everyone} == {t1.id, t2.id}


async def test_my_requests_requires_key(client, engine):
    assert (await client.get("/v1/requests")).status_code == 401


async def test_empty_vendor_list_is_200(client, engine):
    r = await client.get("/api/v1/config/vendors", headers=ADMIN_HEADERS)
    assert r.status_code == 200
    assert r.json() == []


ui_built = pytest.mark.skipif(
    not (UI_DIR / "index.html").exists(),
    reason="frontend not built (cd frontend && npm run build)",
)


@ui_built
async def test_ui_routes_serve_index(client):
    for path in ("/ui/", "/ui", "/ui/admin/tenants/3", "/ui/tenant/c/abc"):
        r = await client.get(path)
        assert r.status_code == 200, path
        assert '<div id="root">' in r.text


@ui_built
async def test_ui_static_files_and_root_redirect(client):
    r = await client.get("/ui/favicon.svg")
    assert r.headers["content-type"].startswith("image/svg")
    r = await client.get("/")
    assert r.status_code == 307
    assert r.headers["location"] == "/ui/"


@ui_built
async def test_ui_does_not_serve_files_outside_dist(client):
    for path in (
        "/ui/../../pyproject.toml",
        "/ui/%2e%2e/%2e%2e/pyproject.toml",
    ):
        r = await client.get(path)
        assert "[project]" not in r.text, path


@ui_built
async def test_api_routes_win_over_ui(client, engine):
    r = await client.get("/v1/models")
    assert r.status_code == 401  # API, not the SPA fallback
