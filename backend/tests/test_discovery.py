from fastapi.testclient import TestClient

from app import jobs
from app.discovery import service as discovery
from app.main import app
from app.sites.service import SiteCreateInput, create_site


def test_discovery_registers_and_orders_candidates(isolated_env, monkeypatch):
    known_url = "https://example.org/z-known"
    new_url = "https://example.org/a-new"
    existing = create_site(SiteCreateInput(name="Known collection", entry_url=known_url))
    monkeypatch.setattr(discovery, "discovery_config", lambda: {"search_verified": True})
    monkeypatch.setattr(
        discovery,
        "web_search",
        lambda prompt: (
            {known_url: known_url, new_url: new_url},
            [
                {"name": "Known collection", "url": known_url, "origin_url": known_url},
                {"name": "New collection", "url": new_url, "origin_url": new_url},
            ],
        ),
    )

    client = TestClient(app)
    response = client.post("/api/v1/discovery", json={"target_sites": 1, "auto_collect": False})
    assert response.status_code == 202
    data = response.json()
    jobs.execute(data["job_id"], heartbeat=False)

    result = client.get(f"/api/v1/discovery/{data['id']}").json()
    assert result["state"] == "completed", result["error"]
    assert result["search_rounds"] == 1
    assert [(c["url"], c["state"]) for c in result["candidates"]] == [
        (known_url, "duplicate"),
        (new_url, "registered"),
    ]
    duplicate, registered = result["candidates"]
    assert duplicate["site_id"] == existing["id"]
    assert client.get(f"/api/v1/sites/{registered['site_id']}").json()["entry_url"] == new_url
