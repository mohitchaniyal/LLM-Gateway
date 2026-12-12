"""Pure functions: pricing, schema conversion, error mapping, key helpers."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from llm_gateway.apps.config.models import VendorModel
from llm_gateway.apps.inference.schemas import (
    ChatCompletionMessage,
    openai_usage,
)
from llm_gateway.apps.inference.services import provider_http_error
from llm_gateway.apps.tenants.services import AuthContext, is_expired
from llm_gateway.apps.usage.services import compute_cost, spend_key
from llm_gateway.core.llm import ProviderError, Usage
from llm_gateway.core.security import (
    decrypt_api_key,
    encrypt_api_key,
    generate_virtual_key,
    hash_virtual_key,
    verify_admin_key,
)


def model(**prices) -> VendorModel:
    defaults = dict(
        price_per_m_input_tokens=Decimal("3"),
        price_per_m_output_tokens=Decimal("15"),
        price_per_m_cached_tokens=Decimal("0.3"),
        price_per_m_cache_writes_tokens=Decimal("3.75"),
    )
    return VendorModel(
        name="m", vendor_id=1, tier_id=1, **{**defaults, **prices}
    )


# ------------------------------------------------------------------ pricing
def test_compute_cost_uses_every_token_type():
    usage = Usage(
        input_tokens=1_000_000,
        output_tokens=100_000,
        cached_tokens=2_000_000,
        cache_write_tokens=400_000,
    )
    # 3 + 1.5 + 0.6 + 1.5
    assert compute_cost(model(), usage) == Decimal("6.6")


def test_compute_cost_zero_usage():
    assert compute_cost(model(), Usage()) == 0


def test_spend_key_is_per_tenant_per_month():
    when = datetime(2026, 3, 9, tzinfo=UTC)
    assert spend_key(7, when) == "spend:7:2026-03"


def test_usage_total():
    assert Usage(1, 2, 3, 4).total == 10


# ------------------------------------------------------------------ schemas
def test_message_string_content():
    msg = ChatCompletionMessage(role="user", content="hello")
    assert msg.to_chat_message().content == "hello"


def test_message_content_parts_keep_text_only():
    msg = ChatCompletionMessage(
        role="user",
        content=[
            {"type": "text", "text": "look at "},
            {"type": "image_url", "image_url": {"url": "http://x"}},
            {"type": "text", "text": "this"},
        ],
    )
    assert msg.to_chat_message().content == "look at this"


def test_developer_role_maps_to_system():
    msg = ChatCompletionMessage(role="developer", content="rules")
    assert msg.to_chat_message().role == "system"


def test_openai_usage_counts_cached_as_prompt():
    out = openai_usage(Usage(input_tokens=6, output_tokens=2, cached_tokens=4))
    assert out["prompt_tokens"] == 10
    assert out["completion_tokens"] == 2
    assert out["total_tokens"] == 12
    assert out["prompt_tokens_details"]["cached_tokens"] == 4


# ------------------------------------------------------------ error mapping
@pytest.mark.parametrize(
    ("upstream", "expected"),
    [
        (429, 429),  # upstream rate limit passes through
        (400, 400),  # bad request (e.g. invalid params) passes through
        (404, 404),
        (401, 502),  # our vendor key is wrong: not the caller's fault
        (403, 502),
        (500, 502),
        (503, 502),
    ],
)
def test_provider_http_error_mapping(upstream, expected):
    err = provider_http_error(ProviderError(upstream, "boom"))
    assert err.status_code == expected
    assert "boom" in err.detail


# --------------------------------------------------------------- security
def test_virtual_keys_are_unique_and_prefixed():
    a, b = generate_virtual_key(), generate_virtual_key()
    assert a != b
    assert a.startswith("vk-") and len(a) > 40


def test_key_hash_is_stable_and_not_the_key():
    key = generate_virtual_key()
    assert hash_virtual_key(key) == hash_virtual_key(key)
    assert key not in hash_virtual_key(key)
    assert len(hash_virtual_key(key)) == 64


def test_vendor_key_encryption_round_trip():
    token = encrypt_api_key("sk-secret")
    assert "sk-secret" not in token
    assert decrypt_api_key(token) == "sk-secret"


def test_verify_admin_key():
    assert verify_admin_key("test-admin-key")
    assert not verify_admin_key("wrong")


def _ctx(expires_at):
    return AuthContext(
        key_id=1,
        key_prefix="vk-abcde",
        tenant_id=1,
        tenant_name="t",
        allowed_models=None,
        rpm_limit=None,
        tpm_limit=None,
        monthly_budget_usd=None,
        expires_at=expires_at,
    )


def test_is_expired():
    now = datetime.now(UTC)
    assert not is_expired(_ctx(None))
    assert not is_expired(_ctx(now + timedelta(hours=1)))
    assert is_expired(_ctx(now - timedelta(seconds=1)))


class TestVendorKeyValidation:
    def test_strips_whitespace_and_smart_quotes(self):
        from llm_gateway.apps.config.schemas import VendorIn

        v = VendorIn(name="openai", api_key=" “sk-abc123”\n", is_active=True)
        assert v.api_key == "sk-abc123"

    @pytest.mark.parametrize("bad", ["", '  "" ', "sk-ab c", "sk-éabc"])
    def test_rejects_unusable_keys(self, bad):
        from pydantic import ValidationError

        from llm_gateway.apps.config.schemas import VendorIn

        with pytest.raises(ValidationError):
            VendorIn(name="openai", api_key=bad, is_active=True)
