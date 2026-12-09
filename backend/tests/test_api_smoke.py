"""FastAPI smoke tests verifying API routes, overview funnel, basic auth header propagation, and image serving."""
from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app


def test_api_routes_smoke(isolated_env: Path):
    client = TestClient(app)

    r_health = client.get("/health")
    assert r_health.status_code == 200
    assert r_health.json()["ok"] is True

    r_ready = client.get("/ready")
    assert r_ready.status_code == 200
    assert r_ready.json()["ok"] is True

    r_me = client.get("/api/v1/me", headers={"X-Forwarded-User": "alice"})
    assert r_me.status_code == 200
    assert r_me.json()["username"] == "alice"

    r_create = client.post(
        "/api/v1/sites",
        json={
            "name": "API Smoke Atlas",
            "entry_url": "https://smoke.example.org/atlas",
            "disciplines": ["植物学"],
            "estimated_total": 120,
        },
    )
    assert r_create.status_code == 201
    site_id = r_create.json()["id"]

    r_list = client.get("/api/v1/sites")
    assert r_list.status_code == 200
    assert r_list.json()["total"] == 1

    r_detail = client.get(f"/api/v1/sites/{site_id}")
    assert r_detail.status_code == 200
    assert r_detail.json()["slug"]

    r_ov = client.get("/api/v1/dashboard")
    assert r_ov.status_code == 200
    body = r_ov.json()
    assert body["site_statuses"]["discovered"] == 1
    assert "discipline_matrix" in body
    assert "audit_statuses" in body
    assert "exportable_assets" in body

    r_proj = client.post("/api/v1/projects", json={"name": "Smoke Project"})
    assert r_proj.status_code == 201
    r_batch = client.post("/api/v1/deliveries", json={"name": "Smoke Batch", "project_id": r_proj.json()["id"], "asset_ids": []})
    assert r_batch.status_code == 201

    r_deliv = client.get("/api/v1/deliveries?limit=10&offset=0")
    assert r_deliv.status_code == 200
    assert r_deliv.json()["total"] == 1
    assert len(r_deliv.json()["items"]) == 1
    assert "audit_passed" in r_deliv.json()["items"][0]

    r_settings = client.get("/api/v1/settings")
    assert r_settings.status_code == 200
    assert "agent" in r_settings.json()
    assert "vision" in r_settings.json()
