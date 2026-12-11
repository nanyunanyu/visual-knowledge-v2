from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app


def test_alerts_api_and_dashboard_separation(isolated_env):
    client = TestClient(app)
    dashboard = client.get("/api/v1/dashboard")
    assert dashboard.status_code == 200
    assert "alerts" not in dashboard.json()

    settings = client.put("/api/v1/alerts/email-settings", json={
        "enabled": False,
        "host": "smtp.example.com",
        "port": 587,
        "security": "starttls",
        "sender_email": "alerts@example.com",
        "recipients": ["first@example.com", "second@example.com"],
        "password": "secret-value",
    })
    assert settings.status_code == 200
    assert settings.json()["recipients"] == ["first@example.com", "second@example.com"]
    assert settings.json()["password"] == ""
    assert settings.json()["password_configured"] is True

    readback = client.get("/api/v1/alerts/email-settings")
    assert readback.status_code == 200
    assert readback.json()["password"] == ""

    alerts = client.get("/api/v1/alerts")
    assert alerts.status_code == 200
    assert alerts.json()["items"] == []


def test_billing_endpoints_share_settings_and_preserve_price_source(isolated_env):
    client = TestClient(app)
    payload = {"currency": "USD", "daily_budget": 10, "monthly_budget": 100,
        "rates": [{"provider": "https://api.example.com/v1/responses", "model": "model", "input_price_per_million": 2, "output_price_per_million": 4,
                   "currency": "USD", "price_source": "litellm", "reference_price": True, "price_fetched_at": "2026-12-10T00:00:00Z"}]}
    saved = client.put("/api/v1/alerts/billing-settings", json=payload)
    assert saved.status_code == 200
    assert saved.json()["rates"][0]["provider"] == "https://api.example.com/v1"
    assert saved.json()["rates"][0]["price_source"] == "litellm"
    assert client.get("/api/v1/alerts/billing-settings").json() == saved.json()
    assert client.get("/api/v1/settings").json()["billing"] == saved.json()
    assert client.post("/api/v1/settings/billing", json={"currency": "USD", "rates": []}).status_code == 200
    assert client.get("/api/v1/alerts/billing-settings").json()["rates"] == []
    assert client.post("/api/v1/alerts/billing-models", json={"kind": "unsupported"}).status_code == 422


def test_production_rules_defaults_and_persistence_are_independent(isolated_env):
    client = TestClient(app)
    billing_before = client.get("/api/v1/alerts/billing-settings").json()
    email_before = client.get("/api/v1/alerts/email-settings").json()
    defaults = client.get("/api/v1/alerts/rules-settings")
    assert defaults.status_code == 200
    assert defaults.json() == {
        "no_ingest_enabled": True, "no_ingest_hours": 3,
        "token_without_ingest_enabled": True, "token_without_ingest_threshold": 500_000,
    }
    payload = {
        "no_ingest_enabled": False, "no_ingest_hours": 6,
        "token_without_ingest_enabled": True, "token_without_ingest_threshold": 1_000_000_000_000,
    }
    saved = client.put("/api/v1/alerts/rules-settings", json=payload)
    assert saved.status_code == 200
    assert saved.json() == payload
    assert client.get("/api/v1/alerts/rules-settings").json() == payload
    assert client.get("/api/v1/alerts/billing-settings").json() == billing_before
    assert client.get("/api/v1/alerts/email-settings").json() == email_before
    assert client.get("/api/v1/alerts").json()["items"] == []


def test_production_rules_reject_invalid_values_without_overwriting_settings(isolated_env):
    client = TestClient(app)
    defaults = client.get("/api/v1/alerts/rules-settings").json()
    for field, values in (
        ("no_ingest_hours", [0, -1, 721, 1.5, 3.0, "3", True, None]),
        ("token_without_ingest_threshold", [0, -1, 1_000_000_000_001, 1.5, "500000", True, None]),
        ("no_ingest_enabled", ["false", 0, None]),
        ("token_without_ingest_enabled", ["true", 1, None]),
        ("unknown_field", [True]),
    ):
        for value in values:
            response = client.put("/api/v1/alerts/rules-settings", json={**defaults, field: value})
            assert response.status_code == 422, (field, value, response.json())
    assert client.get("/api/v1/alerts/rules-settings").json() == defaults


@pytest.mark.parametrize("hours,tokens", [(1, 1), (720, 1_000_000_000_000)])
def test_production_rules_accept_threshold_limits(isolated_env, hours, tokens):
    response = TestClient(app).put("/api/v1/alerts/rules-settings", json={
        "no_ingest_hours": hours, "token_without_ingest_threshold": tokens,
    })
    assert response.status_code == 200
    assert response.json()["no_ingest_hours"] == hours
    assert response.json()["token_without_ingest_threshold"] == tokens
