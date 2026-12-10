from __future__ import annotations

import pytest
from decimal import Decimal
from pydantic import ValidationError

from app import config
from app.billing import pricing
from app.billing.catalog import BillingModelsInput, billing_models
from app.billing.settings import BillingSettingsInput, ModelRate
from app.billing.usage import calculate_cost, normalize_usage
from app.llm import client


@pytest.mark.parametrize("kind", ["agent", "vision", "audit"])
def test_saved_connection_catalog_deduplicates_and_uses_exact_reference_prices(monkeypatch, kind):
    monkeypatch.setattr(config, "profile", lambda _: {"base_url": "https://relay.example/v1", "api_key": "saved-secret"})
    monkeypatch.setattr(config, "effective_audit_profile", lambda: {"effective_base_url": "https://relay.example/v1", "_api_key": "saved-secret"})
    calls = []
    def request(url, key, action, body, **kwargs):
        calls.append((url, key, body))
        return {"data": [{"id": "known"}, {"id": "known"}, {"id": "other/known"}, {"id": "unknown"}, {"id": " "}, {}]}
    monkeypatch.setattr(client, "provider_request", request)
    monkeypatch.setattr(pricing, "public_catalog", lambda: ({"known": {"input_cost_per_token": 0.000002, "output_cost_per_token": 0.000004}}, "2026-12-10T00:00:00+00:00"))
    result = billing_models(BillingModelsInput(kind=kind))
    assert calls == [("https://relay.example/v1/models", "saved-secret", None)]
    assert result["provider"] == "https://relay.example/v1"
    assert [item["model"] for item in result["models"]] == ["known", "other/known", "unknown"]
    assert result["models"][0]["input_price_per_million"] == 2
    assert result["models"][0]["cache_read_price_per_million"] is None
    assert result["models"][0]["reference_price"] is True
    assert result["models"][1]["input_price_per_million"] is None
    assert result["models"][1]["price_error"]
    assert "saved-secret" not in str(result)
    assert client.list_models(kind, client.ModelLookupInput(base_url="https://relay.example/v1")) == {"models": [{"id": "known"}, {"id": "other/known"}, {"id": "unknown"}]}


def test_openrouter_prices_take_priority_and_zero_prices_are_valid(monkeypatch):
    monkeypatch.setattr(client, "model_catalog", lambda *_: ("https://openrouter.ai/api/v1", [{"id": "free-model", "pricing": {"prompt": "0", "completion": "0"}}]))
    monkeypatch.setattr(config, "profile", lambda _: {"base_url": "https://openrouter.ai/api/v1"})
    monkeypatch.setattr(pricing, "public_catalog", lambda: pytest.fail("Provider price should avoid public lookup"))
    result = billing_models(BillingModelsInput(kind="agent"))["models"][0]
    assert result["input_price_per_million"] == 0
    assert result["output_price_per_million"] == 0
    assert result["price_source"] == "openrouter"
    assert result["reference_price"] is False


def test_catalog_failure_keeps_models_and_marks_missing_prices(monkeypatch):
    monkeypatch.setattr(client, "model_catalog", lambda *_: ("https://relay.example/v1", [{"id": "model"}]))
    monkeypatch.setattr(config, "profile", lambda _: {"base_url": "https://relay.example/v1"})
    def unavailable():
        raise OSError("offline")
    monkeypatch.setattr(pricing, "public_catalog", unavailable)
    item = billing_models(BillingModelsInput(kind="vision"))["models"][0]
    assert item["model"] == "model"
    assert item["input_price_per_million"] is None
    assert "不可用" in item["price_error"]


@pytest.mark.parametrize("amount", [None, True, "NaN", "Infinity", "-0.1", "not-a-price"])
def test_invalid_reference_price_is_not_zero(amount):
    assert pricing.reference_quote("m", {"m": {"input_cost_per_token": amount, "output_cost_per_token": 0}}, fetched_at="now") is None


def test_public_catalog_cache_expires_after_one_hour(monkeypatch):
    times = [100.0]
    calls = []
    class Response:
        def raise_for_status(self): pass
        def json(self): return {"m": {"input_cost_per_token": 0}}
    monkeypatch.setattr(pricing, "_catalog_cache", None)
    monkeypatch.setattr(pricing, "monotonic", lambda: times[0])
    monkeypatch.setattr(pricing.httpx, "get", lambda url, **kwargs: calls.append((url, kwargs)) or Response())
    pricing.public_catalog()
    pricing.public_catalog()
    assert len(calls) == 1
    assert "headers" not in calls[0][1]
    times[0] += 3601
    pricing.public_catalog()
    assert len(calls) == 2


def test_model_identity_and_currency_validation():
    rate = {"provider": "https://API.example/v1/responses", "model": " model ", "input_price_per_million": 1, "output_price_per_million": 2}
    normalized = ModelRate(**rate)
    assert normalized.provider == "https://api.example/v1"
    assert normalized.model == "model"
    assert normalized.price_source == "manual"
    assert normalized.cache_read_price_per_million is None
    with pytest.raises(ValidationError):
        ModelRate(**{**rate, "model": " "})
    with pytest.raises(ValidationError):
        BillingSettingsInput(currency="CNY", rates=[normalized])
    with pytest.raises(ValidationError):
        BillingSettingsInput(rates=[normalized, ModelRate(**{**rate, "provider": "https://api.example/v1/models"})])


@pytest.mark.parametrize(("usage", "input_tokens", "cache_tokens"), [
    ({"prompt_tokens": 100, "completion_tokens": 20, "prompt_tokens_details": {"cached_tokens": 40}}, 100, 40),
    ({"input_tokens": 60, "output_tokens": 20, "cache_read_input_tokens": 40}, 100, 40),
])
def test_usage_normalization_and_cache_price(usage, input_tokens, cache_tokens):
    normalized = normalize_usage(usage)
    assert normalized is not None
    assert (normalized.input_tokens, normalized.cache_read_tokens) == (input_tokens, cache_tokens)
    cost = calculate_cost(normalized, input_price=Decimal("2"), output_price=Decimal("4"), cache_read_price=Decimal("0.5"))
    assert cost == Decimal("0.00022")
