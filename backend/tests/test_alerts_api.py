from __future__ import annotations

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
