from __future__ import annotations

from fastapi.testclient import TestClient

from app.db import db_session
from app.db.models import ModelCallLog
from app.main import app
from app.usage import begin_model_call, finish_model_call, model_call_chain, usage_context


def _make_call(*, model: str, stage: str, status: str, prompt: str, response: str = "") -> int:
    with model_call_chain(), usage_context(site_id="site-1", stage=stage):
        call_id = begin_model_call(provider="https://models.example/v1", model=model,
                                   endpoint="https://models.example/v1/responses", action="test",
                                   request_payload={"model": model, "input": prompt})
        finish_model_call(call_id, status=status, response_payload={"output_text": response}, raw_response=response,
                          http_status=200, duration_ms=123)
        return call_id


def test_model_call_listing_filters_and_detail_chain(isolated_env):
    first_id = _make_call(model="vision-a", stage="recognition", status="failed", prompt="first prompt")
    second_id = _make_call(model="vision-b", stage="audit", status="succeeded", prompt="second prompt", response="answer")
    with db_session() as db:
        row = db.get(ModelCallLog, second_id)
        assert row is not None
        row.logical_call_id = "shared-logical-call"
        row.attempt_no = 2
        row.parent_call_id = first_id
        first = db.get(ModelCallLog, first_id)
        first.logical_call_id = "shared-logical-call"
        first.attempt_no = 1

    client = TestClient(app)
    response = client.get("/api/v1/model-calls", params={"q": "second prompt", "status": "succeeded", "limit": 1})
    assert response.status_code == 200
    payload = response.json()
    assert payload["total"] == 1 and len(payload["items"]) == 1
    assert payload["items"][0]["id"] == second_id
    assert payload["items"][0]["attempt_count"] == 2
    assert "request_payload" not in payload["items"][0]

    paged = client.get("/api/v1/model-calls", params={"stage": "recognition", "site_id": "site-1", "order": "asc", "limit": 1, "offset": 0})
    assert paged.status_code == 200
    assert paged.json()["total"] == 1
    assert paged.json()["items"][0]["id"] == first_id

    by_time = client.get("/api/v1/model-calls", params={
        "start": "2000-01-01T00:00:00Z", "end": "2100-01-01T00:00:00Z", "order": "desc", "limit": 1, "offset": 1,
    })
    assert by_time.status_code == 200
    assert by_time.json()["total"] == 2
    assert by_time.json()["items"][0]["id"] == first_id

    detail = client.get(f"/api/v1/model-calls/{second_id}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["request_payload"]["input"] == "second prompt"
    assert body["response_payload"]["output_text"] == "answer"
    assert [row["attempt_no"] for row in body["attempts"]] == [1, 2]
    assert body["attempts"][1]["parent_call_id"] == first_id


def test_model_call_detail_redacts_image_bytes_and_credentials(isolated_env):
    with model_call_chain():
        call_id = begin_model_call(provider="https://models.example/v1", model="vision",
                                   endpoint="https://models.example/v1/responses", action="test",
                                   request_payload={"model": "vision", "api_key": "sk-secret",
                                                    "input": [{"image_url": "data:image/jpeg;base64,aGVsbG8="}]},
                                   secrets=("sk-secret",))
        finish_model_call(call_id, status="succeeded", response_payload={"text": "ok"}, raw_response='{"text":"ok"}')
    client = TestClient(app)
    payload = client.get(f"/api/v1/model-calls/{call_id}").json()
    assert payload["request_payload"]["api_key"] == "[REDACTED]"
    image_url = payload["request_payload"]["input"][0]["image_url"]
    assert "base64" not in str(image_url)
    assert payload["image_metadata"][0]["size_bytes"] == 5
    assert payload["image_metadata"][0]["sha256"]
