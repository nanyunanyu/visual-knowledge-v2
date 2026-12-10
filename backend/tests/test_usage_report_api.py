from __future__ import annotations

import pytest
from datetime import datetime, timedelta, timezone
from fastapi.testclient import TestClient

from app.main import app
from app.notifications import smtp
from app.usage_reports.delivery import dispatch_usage_reports


def test_usage_report_api_requires_saved_smtp_and_keeps_independent_switch(isolated_env, monkeypatch):
    client = TestClient(app)
    initial = client.get("/api/v1/alerts/usage-reports/settings")
    assert initial.status_code == 200
    assert initial.json()["enabled"] is False
    assert initial.json()["interval_minutes"] == 60
    assert initial.json()["selected_periods"] == ["today", "total"]
    assert initial.json()["smtp_ready"] is False
    assert client.put("/api/v1/alerts/usage-reports/settings", json={"enabled": True, "interval_minutes": 60}).status_code == 422
    assert client.post("/api/v1/alerts/usage-reports/send").status_code == 422
    assert client.put("/api/v1/alerts/email-settings", json={"enabled": False, "host": "smtp.example.com", "port": 587, "sender_email": "reports@example.com", "recipients": ["ops@example.com"]}).status_code == 200
    enabled = client.put("/api/v1/alerts/usage-reports/settings", json={"enabled": True, "interval_minutes": 1})
    assert enabled.status_code == 200
    assert enabled.json()["next_run_at"]
    assert client.get("/api/v1/alerts/email-settings").json()["enabled"] is False
    queued = client.post("/api/v1/alerts/usage-reports/send")
    assert queued.status_code == 202
    assert queued.json()["status"] == "pending"
    assert client.get("/api/v1/alerts/usage-reports/settings").json()["last_status"] == "pending"
    sent = []
    monkeypatch.setattr(smtp, "_deliver", lambda **kwargs: sent.append(kwargs))
    dispatch_usage_reports()
    assert len(sent) == 1
    assert "当天消耗 token：0" in sent[0]["body"]
    assert "累计费用：0.00000000 USD" in sent[0]["body"]
    assert client.get("/api/v1/alerts/usage-reports/settings").json()["last_status"] == "sent"


def test_usage_report_api_saves_periods_and_next_send_time(isolated_env):
    client = TestClient(app)
    client.put("/api/v1/alerts/email-settings", json={"enabled": False, "host": "smtp.example.com", "port": 587,
        "sender_email": "reports@example.com", "recipients": ["ops@example.com"]})
    next_run = datetime.now(timezone.utc) + timedelta(hours=2)
    response = client.put("/api/v1/alerts/usage-reports/settings", json={
        "enabled": True, "interval_minutes": 30, "selected_periods": ["month"],
        "next_run_at": next_run.isoformat(),
    })
    assert response.status_code == 200
    assert response.json()["selected_periods"] == ["month"]
    assert datetime.fromisoformat(response.json()["next_run_at"]) == next_run


@pytest.mark.parametrize("minutes", [0, -1, 1.5, "60", True, 525601])
def test_report_interval_rejects_invalid_values(isolated_env, minutes):
    response = TestClient(app).put("/api/v1/alerts/usage-reports/settings", json={"enabled": False, "interval_minutes": minutes})
    assert response.status_code == 422
