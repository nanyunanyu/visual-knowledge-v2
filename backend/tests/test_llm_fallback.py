"""Tests for OpenAI Responses -> Chat Completions compatibility and automatic fallback."""
from __future__ import annotations

import io
import json
from pathlib import Path
from urllib.error import HTTPError, URLError

import pytest
from sqlalchemy import select

from app.db import db_session
from app.db.models import ModelUsage
from app.db.models import ModelCallLog
from app.errors import BusinessError
from app.jobs.repository import LeaseLost
from app.llm import agent as llm_agent
from app.llm import client as llm_client
from app.vision import service as vision_svc


class _FakeHTTPResponse:
    def __init__(self, payload: bytes, *, content_type: str = "application/json") -> None:
        self._payload = payload
        self.headers = {"Content-Type": content_type}

    def read(self) -> bytes:
        return self._payload

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, *args) -> None:
        return None


def _http_error(url: str, code: int, message: str) -> HTTPError:
    body = json.dumps({"error": {"message": message}}).encode("utf-8")
    return HTTPError(url, code, message, {}, io.BytesIO(body))


def test_audit_model_test_falls_back_on_not_implemented_and_caches_endpoint(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, dict]] = []

    def fake_open_url(req, timeout: int):
        body = json.loads(req.data.decode("utf-8"))
        seen.append((req.full_url, body))
        if req.full_url.endswith("/responses"):
            raise _http_error(req.full_url, 500, "not implemented (request id: 20261214075140512881728HO3gb1od)")
        sse = (
            'data: {"choices":[{"delta":{"content":"{\\"ok\\": true}"}}]}\n\n'
            'data: {"choices":[],"usage":{"prompt_tokens":120,"completion_tokens":8}}\n\n'
            "data: [DONE]\n\n"
        ).encode("utf-8")
        return _FakeHTTPResponse(sse, content_type="text/event-stream")

    monkeypatch.setattr(llm_client, "_open_url", fake_open_url)

    payload = llm_client.ModelTestInput(
        base_url="https://relay.example.com/v1",
        api_key="sk-test-opus",
        model="claude-opus-4-5",
        reasoning_effort="high",
    )
    first = llm_client.test_model_config("audit", payload)
    assert first["ok"] is True
    assert "Chat Completions 兼容" in first["message"]
    assert len(seen) == 2
    assert seen[0][0] == "https://relay.example.com/v1/responses"
    assert seen[1][0] == "https://relay.example.com/v1/chat/completions"

    chat_body = seen[1][1]
    assert chat_body["model"] == "claude-opus-4-5"
    assert chat_body["max_tokens"] == 500
    assert chat_body["reasoning_effort"] == "high"
    assert chat_body["stream"] is True
    assert chat_body["stream_options"] == {"include_usage": True}
    assert "store" not in chat_body
    parts = chat_body["messages"][0]["content"]
    assert parts[0] == {"type": "text", "text": 'Reply strictly with JSON: {"ok": true}'}
    assert parts[1]["type"] == "image_url"
    assert parts[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")

    # Second call uses cached endpoint preference directly.
    second = llm_client.test_model_config("audit", payload)
    assert second["ok"] is True
    assert len(seen) == 3
    assert seen[2][0] == "https://relay.example.com/v1/chat/completions"

    with db_session() as db:
        rows = db.scalars(select(ModelUsage).order_by(ModelUsage.id)).all()
    assert len(rows) == 3
    assert [r.status for r in rows] == ["failed", "succeeded", "succeeded"]
    assert all(r.provider == "https://relay.example.com/v1" for r in rows)
    assert rows[1].input_tokens == 120 and rows[1].output_tokens == 8
    with db_session() as db:
        calls = db.scalars(select(ModelCallLog).order_by(ModelCallLog.id)).all()
    assert len(calls) == 3
    assert len({call.logical_call_id for call in calls[:2]}) == 1
    assert calls[0].attempt_no == 1 and calls[1].attempt_no == 2
    assert calls[0].http_status == 500 and calls[1].http_status == 200
    assert calls[1].image_metadata
    assert "base64," not in json.dumps(calls[1].request_payload)
    assert calls[1].image_metadata[0]["mime_type"] == "image/jpeg"
    assert calls[1].raw_response == ""
    assert calls[1].request_payload == {} and calls[1].response_payload == {}


def test_audit_write_failure_stops_request_before_provider_call(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []

    def fake_open_url(req, timeout: int):
        seen.append(req.full_url)
        return _FakeHTTPResponse(b'{"output_text":"unexpected"}')

    def fail_audit(**kwargs):
        raise RuntimeError("audit database unavailable")

    monkeypatch.setattr(llm_client, "_open_url", fake_open_url)
    monkeypatch.setattr(llm_client, "begin_model_call", fail_audit)

    with pytest.raises(RuntimeError, match="audit database unavailable"):
        llm_client.provider_request(
            "https://relay.example.com/v1/responses",
            "sk-key",
            "audit failure test",
            {"model": "test-model", "input": "hello"},
        )

    assert seen == []


def test_model_catalog_get_is_not_added_to_audit_or_billing(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.db.models import ModelCallLog

    seen: list[str] = []

    def fake_open_url(req, timeout: int):
        seen.append(req.full_url)
        assert req.method == "GET"
        return _FakeHTTPResponse(b'{"data":[{"id":"model-a"}]}')

    monkeypatch.setattr(llm_client, "_open_url", fake_open_url)
    result = llm_client.list_models(
        "agent",
        llm_client.ModelLookupInput(base_url="https://relay.example.com/v1", api_key="sk-key"),
    )

    assert result == {"models": [{"id": "model-a"}]}
    assert seen == ["https://relay.example.com/v1/models"]
    with db_session() as db:
        assert db.scalar(select(ModelCallLog.id)) is None
        assert db.scalar(select(ModelUsage.id)) is None


def test_connection_and_stream_parse_failures_are_saved(isolated_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_connection(req, timeout: int):
        raise URLError(ConnectionResetError("connection reset"))

    monkeypatch.setattr(llm_client, "_open_url", fail_connection)
    with pytest.raises(BusinessError, match="连接中断"):
        llm_client.provider_request("https://relay.example.com/v1/responses", "sk-key", "连接错误测试", {"model": "audit-model", "input": "hello"})

    def malformed_stream(req, timeout: int):
        return _FakeHTTPResponse(b'data: {"type":"response.created"}\n\n', content_type="text/event-stream")

    monkeypatch.setattr(llm_client, "_open_url", malformed_stream)
    with pytest.raises(BusinessError, match="未返回可用文本内容"):
        llm_client.provider_request("https://relay.example.com/v1/responses", "sk-key", "流解析错误测试", {"model": "audit-model", "input": "hello", "stream": True})

    with db_session() as db:
        rows = db.scalars(select(ModelCallLog).order_by(ModelCallLog.id)).all()
    assert [row.status for row in rows] == ["failed", "failed"]
    assert rows[0].error_type == "ConnectionResetError"
    assert "模型连接中断" in rows[0].error_detail
    assert rows[1].raw_response == "" and rows[1].response_payload == {}
    assert "可用文本内容" in rows[1].error_detail


def test_http_error_body_is_saved_and_lease_loss_is_recorded_before_no_request(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def provider_error(req, timeout: int):
        raise _http_error(req.full_url, 429, "rate limit; provider trace 123")

    monkeypatch.setattr(llm_client, "_open_url", provider_error)
    with pytest.raises(BusinessError, match="HTTP 429"):
        llm_client.provider_request("https://relay.example.com/v1/responses", "sk-key", "HTTP 错误测试", {"model": "audit-model", "input": "hello"})

    requested: list[str] = []

    def must_not_request(req, timeout: int):
        requested.append(req.full_url)
        return _FakeHTTPResponse(b'{"output_text":"unexpected"}')

    def lose_lease():
        raise LeaseLost("lease lost")

    monkeypatch.setattr(llm_client, "_open_url", must_not_request)
    monkeypatch.setattr(llm_client.job_repo, "before_external_call", lose_lease)
    with pytest.raises(LeaseLost):
        llm_client.provider_request("https://relay.example.com/v1/responses", "sk-key", "租约丢失测试", {"model": "audit-model", "input": "hello"})

    assert requested == []
    with db_session() as db:
        rows = db.scalars(select(ModelCallLog).order_by(ModelCallLog.id)).all()
    assert rows[0].status == "failed" and rows[0].http_status == 429
    assert rows[0].response_payload == {} and rows[0].raw_response == ""
    assert "rate limit" in rows[0].error_detail
    assert rows[1].status == "interrupted" and rows[1].error_type == "LeaseLost"


def test_chat_fallback_strips_unsupported_reasoning_effort_and_stream_options(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, dict]] = []

    def fake_open_url(req, timeout: int):
        body = json.loads(req.data.decode("utf-8"))
        seen.append((req.full_url, body))
        if req.full_url.endswith("/responses"):
            raise _http_error(req.full_url, 404, "unknown endpoint /responses")
        if "reasoning_effort" in body:
            raise _http_error(req.full_url, 400, "unsupported parameter: reasoning_effort")
        if "stream_options" in body:
            raise _http_error(req.full_url, 400, "unknown field: stream_options")
        return _FakeHTTPResponse(
            json.dumps(
                {
                    "choices": [{"message": {"content": '{"ok": true}'}}],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 4},
                }
            ).encode("utf-8")
        )

    monkeypatch.setattr(llm_client, "_open_url", fake_open_url)
    usage: dict = {}
    res = vision_svc._call_vision_responses(
        "https://proxy.example.com/v1",
        "sk-key",
        "opus-compat",
        "high",
        "视觉初筛",
        "测试提示词",
        "AAAA",
        1024,
        usage,
    )
    assert llm_client.response_answer(res) == '{"ok": true}'
    assert usage["prompt_tokens"] == 50 and usage["completion_tokens"] == 4
    assert [url for url, _ in seen] == [
        "https://proxy.example.com/v1/responses",
        "https://proxy.example.com/v1/chat/completions",
        "https://proxy.example.com/v1/chat/completions",
        "https://proxy.example.com/v1/chat/completions",
    ]
    assert "reasoning_effort" not in seen[-1][1]
    assert "stream_options" not in seen[-1][1]

    with db_session() as db:
        rows = db.scalars(select(ModelUsage)).all()
        calls = db.scalars(select(ModelCallLog).order_by(ModelCallLog.id)).all()
    assert len(rows) == 4 and [row.status for row in rows] == ["failed", "failed", "failed", "succeeded"]
    assert len(calls) == 4
    assert len({call.logical_call_id for call in calls}) == 1
    assert [call.attempt_no for call in calls] == [1, 2, 3, 4]
    assert [call.status for call in calls] == ["failed", "failed", "failed", "succeeded"]


def test_non_unsupported_error_does_not_fall_back(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []

    def fake_open_url(req, timeout: int):
        seen.append(req.full_url)
        raise _http_error(req.full_url, 500, "upstream rate limit exceeded")

    monkeypatch.setattr(llm_client, "_open_url", fake_open_url)
    with pytest.raises(BusinessError, match="HTTP 500"):
        llm_client.responses_request_with_fallback(
            "https://relay.example.com/v1",
            "sk-key",
            "测试 audit 模型",
            {"model": "opus", "input": "hi"},
        )
    assert seen == ["https://relay.example.com/v1/responses"]
    with db_session() as db:
        rows = db.scalars(select(ModelUsage)).all()
    assert len(rows) == 1 and rows[0].status == "failed"


def test_agent_tool_loop_works_via_chat_completions_fallback(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app import config

    config.save_profile(
        "agent",
        config.AgentSettingsInput(
            base_url="https://chat-only.example.com/v1",
            api_key="sk-agent",
            main_agent_model="claude-opus-4-5",
            sub_agent_model="claude-sonnet-4-5",
        ),
    )

    seen_bodies: list[dict] = []

    def fake_open_url(req, timeout: int):
        body = json.loads(req.data.decode("utf-8"))
        if req.full_url.endswith("/responses"):
            raise _http_error(req.full_url, 501, "not implemented")
        seen_bodies.append(body)
        if len(seen_bodies) == 1:
            return _FakeHTTPResponse(
                json.dumps(
                    {
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": None,
                                    "tool_calls": [
                                        {
                                            "id": "call_1",
                                            "type": "function",
                                            "function": {"name": "probe_http", "arguments": '{"url":"https://example.org"}'},
                                        }
                                    ],
                                }
                            }
                        ],
                        "usage": {"prompt_tokens": 100, "completion_tokens": 20},
                    }
                ).encode("utf-8")
            )
        return _FakeHTTPResponse(
            json.dumps(
                {
                    "choices": [{"message": {"role": "assistant", "content": '```json\n{"summary": "ok", "source_order": ["a"]}\n```'}}],
                    "usage": {"prompt_tokens": 140, "completion_tokens": 15},
                }
            ).encode("utf-8")
        )

    monkeypatch.setattr(llm_client, "_open_url", fake_open_url)
    toolbox = llm_agent.ProbeToolbox(entry_url="https://example.org")
    monkeypatch.setattr(toolbox, "call", lambda name, args: {"status": 200, "url": args["url"]})

    out = llm_agent.run_agent_tool_loop(
        "Inspect site",
        toolbox=toolbox,
        schema_name="dispatch_plan",
        schema=llm_agent.DISPATCH_SCHEMA,
        include_test_script=False,
    )
    assert out == {"summary": "ok", "source_order": ["a"]}
    assert seen_bodies[0]["tools"][0]["function"]["name"] == "probe_http"
    assert seen_bodies[0]["response_format"]["type"] == "json_schema"
    # Second turn includes assistant tool_calls + tool output role message.
    roles = [m["role"] for m in seen_bodies[1]["messages"]]
    assert roles == ["user", "assistant", "tool"]
    assert seen_bodies[1]["messages"][2]["tool_call_id"] == "call_1"
