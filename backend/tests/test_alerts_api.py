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
