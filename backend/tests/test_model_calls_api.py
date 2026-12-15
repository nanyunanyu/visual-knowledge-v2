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
    response = client.get("/api/v1/model-calls", params={"q": "vision-b", "status": "succeeded", "limit": 1})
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
    assert body["request_payload"] == {}
    assert body["response_payload"] == {}
    assert body["has_request_body"] is False
    assert body["has_response_body"] is False
    assert client.get("/api/v1/model-calls", params={"q": "second prompt"}).json()["total"] == 0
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
    assert payload["request_payload"] == {}
    assert payload["response_payload"] == {}
    assert payload["raw_response"] == ""
    assert payload["image_metadata"][0]["size_bytes"] == 5
    assert payload["image_metadata"][0]["sha256"]


def test_summary_storage_omits_large_bodies_and_bounds_redacted_errors(isolated_env):
    from sqlalchemy import select
    from app.db.models import ModelUsage

    prompt = "private-prompt-" + "x" * 100_000
    response = "private-response-" + "y" * 100_000
    call_id = begin_model_call(provider="https://models.example/v1", model="vision",
                               endpoint="https://models.example/v1/responses", action="test",
                               request_payload={"model": "vision", "input": prompt, "api_key": "sk-secret"},
                               secrets=("sk-secret",))
    finish_model_call(call_id, status="failed", response_payload={"output_text": response}, raw_response=response,
                      usage={"input_tokens": 100, "output_tokens": 20}, http_status=429, duration_ms=12,
                      error_type="HTTPError", error_detail="sk-secret rate limited " + "z" * 5000,
                      secrets=("sk-secret",))
    with db_session() as db:
        row = db.get(ModelCallLog, call_id)
        bill = db.scalar(select(ModelUsage).where(ModelUsage.model_call_id == call_id))
        assert row.request_payload == {} and row.response_payload == {} and row.raw_response == ""
        assert len(row.error_detail) == 1000 and "sk-secret" not in row.error_detail
        assert "private-prompt" not in row.search_text and "private-response" not in row.search_text
        assert "rate limited" in row.search_text and "sk-secret" not in row.search_text
        assert len(row.search_text) < 2000
        assert row.input_tokens == bill.input_tokens == 100
        assert row.output_tokens == bill.output_tokens == 20
        assert row.duration_ms == 12 and row.http_status == 429


def test_existing_bodies_remain_readable_and_searchable(isolated_env):
    old_id = _make_call(model="legacy", stage="audit", status="succeeded", prompt="")
    with db_session() as db:
        row = db.get(ModelCallLog, old_id)
        row.request_payload = {"input": "historical prompt"}
        row.response_payload = {"output_text": "historical response"}
        row.raw_response = "historical event stream"
        row.search_text = "historical prompt historical response"

    _make_call(model="new-model", stage="audit", status="succeeded", prompt="new prompt")
    client = TestClient(app)
    payload = client.get(f"/api/v1/model-calls/{old_id}").json()
    assert payload["has_request_body"] is True and payload["has_response_body"] is True
    assert payload["request_payload"]["input"] == "historical prompt"
    assert payload["raw_response"] == "historical event stream"
    assert client.get("/api/v1/model-calls", params={"q": "historical prompt"}).json()["total"] == 1
