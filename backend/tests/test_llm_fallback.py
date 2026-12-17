"""Tests for OpenAI Responses -> Chat Completions compatibility and automatic fallback."""
from __future__ import annotations

import io
import json
import ssl
import threading
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError, URLError

import pytest
from sqlalchemy import select

from app import model_settings
from app.db import db_session
from app.db.models import ModelUsage
from app.db.models import ModelCallLog
from app.errors import BusinessError
from app.jobs.repository import LeaseLost
from app.llm import agent as llm_agent
from app.llm import client as llm_client
from app.llm import checks, pi_runner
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
    image_url, colors = checks._test_image()
    monkeypatch.setattr(checks, "_test_image", lambda: (image_url, colors))

    def fake_open_url(req, timeout: int):
        body = json.loads(req.data.decode("utf-8"))
        seen.append((req.full_url, body))
        if req.full_url.endswith("/responses"):
            raise _http_error(req.full_url, 500, "not implemented (request id: 20261214075140512881728HO3gb1od)")
        event = {"choices": [{"delta": {"content": json.dumps({"colors": colors})}}]}
        sse = (
            f"data: {json.dumps(event)}\n\n"
            'data: {"choices":[],"usage":{"prompt_tokens":120,"completion_tokens":8}}\n\n'
            "data: [DONE]\n\n"
        ).encode("utf-8")
        return _FakeHTTPResponse(sse, content_type="text/event-stream")

    monkeypatch.setattr(llm_client, "_open_url", fake_open_url)
    state = model_settings.save_provider(None, model_settings.ProviderInput(
        revision=0, name="Relay", base_url="https://relay.example.com/v1", api_key="sk-test-opus",
    ))
    pid = state["saved_provider_id"]
    model = model_settings.ModelDetails(upstream_id="claude-opus-4-5")
    state = model_settings.save_models(pid, model_settings.ModelsInput(revision=state["revision"], add=[model]))
    state = model_settings.save_binding("audit", model_settings.BindingInput(
        revision=state["revision"], model_id=model_settings.model_id(pid, model.upstream_id), reasoning_effort="high",
    ))
    revision = state["revision"]
    first = checks.run("audit", revision)["bindings"]["audit"]["check"]
    assert first["ok"] is True
    assert first["protocols"] == ["responses", "chat_completions"]
    assert len(seen) == 2
    assert seen[0][0] == "https://relay.example.com/v1/responses"
    assert seen[1][0] == "https://relay.example.com/v1/chat/completions"

    chat_body = seen[1][1]
    assert chat_body["model"] == "claude-opus-4-5"
    assert chat_body["max_tokens"] == 2048
    assert chat_body["reasoning_effort"] == "high"
    assert chat_body["stream"] is True
    assert chat_body["stream_options"] == {"include_usage": True}
    assert "store" not in chat_body
    parts = chat_body["messages"][0]["content"]
    assert parts[0]["type"] == "text" and "colors" in parts[0]["text"]
    assert parts[1]["type"] == "image_url"
    assert parts[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")

    # Second call uses cached endpoint preference directly.
    second = checks.run("audit", revision)["bindings"]["audit"]["check"]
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
    provider, models = llm_client.provider_catalog("https://relay.example.com/v1", "sk-key")

    assert provider == "https://relay.example.com/v1"
    assert models == [{"id": "model-a"}]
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


@pytest.mark.parametrize("terminal", ["completed", "incomplete", "disconnect", "timeout"])
def test_pi_responses_stream_requires_terminal_event(isolated_env, monkeypatch, terminal):
    monkeypatch.setattr(llm_client.time, "sleep", lambda delay: None)
    output = [
        {"type": "reasoning", "id": "rs_1", "summary": []},
        {"type": "function_call", "call_id": "call_1", "name": "lookup", "arguments": '{"key":"one"}'},
    ]
    usage = {"input_tokens": 10, "output_tokens": 5}

    class StreamResponse(_FakeHTTPResponse):
        def read(self):
            pytest.fail("Pi should consume SSE incrementally")

        def __iter__(self):
            yield b'data: {"type":"response.output_text.delta","delta":"partial"}\n'
            yield b"\n"
            if terminal == "timeout":
                raise TimeoutError()
            if terminal == "disconnect":
                return
            event = {"type": f"response.{terminal}", "response": {"output": output, "usage": usage}}
            yield f"data: {json.dumps(event)}\n".encode()
            pytest.fail("Pi should stop reading at the terminal event")

    requests = []

    def open_url(req, timeout):
        requests.append(json.loads(req.data))
        return StreamResponse(b"", content_type="text/event-stream")

    monkeypatch.setattr(llm_client, "_open_url", open_url)
    body = {"model": "stream-test", "input": "hello"}
    args = ("https://relay.example/v1", "test-key", "Pi Agent stream test", body)
    if terminal in {"completed", "incomplete"}:
        result = llm_client.responses_request_with_fallback(*args, stream_responses=True, retry_disconnect=True)
        assert result == {"status": terminal, "output": output, "usage": usage}
    else:
        reason = "模型响应流在完成前中断" if terminal == "disconnect" else "读取模型响应超时"
        with pytest.raises(llm_client.ProviderTransportError, match=reason):
            llm_client.responses_request_with_fallback(*args, stream_responses=True, retry_disconnect=True)
    expected = 1 if terminal in {"completed", "incomplete"} else 3
    assert requests == [{**body, "stream": True}] * expected
    with db_session() as db:
        rows = db.scalars(select(ModelCallLog)).all()
        assert len(rows) == expected
        row = rows[-1]
        assert row.http_status == 200
        assert row.status == {"completed": "succeeded", "incomplete": "incomplete"}.get(terminal, "failed")
        if terminal in {"completed", "incomplete"}:
            assert row.usage_known and (row.input_tokens, row.output_tokens) == (10, 5)
            bill = db.scalars(select(ModelUsage)).one()
            assert bill.usage_known and (bill.input_tokens, bill.output_tokens) == (10, 5)


@pytest.mark.parametrize("code,error,endpoint", [
    (400, "unknown parameter: 'stream'", "/responses"),
    (404, "unknown endpoint", "/chat/completions"),
])
def test_pi_responses_stream_preserves_non_streaming_fallback(isolated_env, monkeypatch, code, error, endpoint):
    seen = []

    def open_url(req, timeout):
        seen.append((req.full_url, json.loads(req.data)))
        if len(seen) == 1:
            raise _http_error(req.full_url, code, error)
        if endpoint == "/chat/completions":
            return _FakeHTTPResponse(b'{"choices":[{"message":{"content":"ready"}}]}')
        return _FakeHTTPResponse(b'{"output":[{"type":"message","content":[{"type":"output_text","text":"ready"}]}]}')

    monkeypatch.setattr(llm_client, "_open_url", open_url)
    base = "https://relay.example/v1"
    result = llm_client.responses_request_with_fallback(
        base, "test-key", "Pi Agent stream fallback test", {"model": "stream-fallback-test", "input": "hello"},
        stream_responses=True, retry_disconnect=True,
    )
    assert llm_client.response_answer(result) == "ready"
    assert [url for url, _ in seen] == [base + "/responses", base + endpoint]
    assert seen[0][1]["stream"] is True
    assert not seen[1][1].get("stream")


@pytest.mark.parametrize("outcome,calls_expected", [
    ("recovers", 2), ("recovers_on_last", 3), ("drops_always", 3),
    ("recovers_after_full_timeout", 2),
    ("drops_after_headers", 3), ("times_out", 3), ("too_little_time", 1),
])
def test_pi_transport_retry_is_bounded_and_audited(isolated_env, monkeypatch, outcome, calls_expected):
    delays = []
    elapsed = 0
    def wait(seconds):
        nonlocal elapsed
        delays.append(seconds)
        elapsed += seconds

    if outcome == "recovers_after_full_timeout":
        monkeypatch.setattr(llm_client, "time", SimpleNamespace(monotonic=lambda: elapsed, sleep=wait))
    else:
        monkeypatch.setattr(llm_client.time, "sleep", delays.append)
    requests = []
    recovers = outcome.startswith("recovers")

    class DroppedResponse(_FakeHTTPResponse):
        def read(self):
            nonlocal elapsed
            if outcome == "recovers_after_full_timeout":
                elapsed += requests[-1][1]
                raise TimeoutError()
            raise ssl.SSLEOFError("body interrupted")

    def open_url(req, timeout):
        assert json.loads(req.data)["stream"] is True
        requests.append((req.full_url, timeout))
        if outcome == "times_out":
            raise TimeoutError()
        if outcome == "drops_after_headers" or (outcome == "recovers_after_full_timeout" and len(requests) == 1):
            return DroppedResponse(b"")
        if not recovers or len(requests) < calls_expected:
            raise URLError(ssl.SSLEOFError("TLS disconnected"))
        return _FakeHTTPResponse(b'{"output_text":"ready","usage":{"input_tokens":5,"output_tokens":1}}')

    monkeypatch.setattr(llm_client, "_open_url", open_url)
    target = model_settings.ResolvedModel(
        model_settings.Connection("pi-test", "Pi test", "https://relay.example/v1", "test-key"), "test-model", "high",
    )
    monkeypatch.setattr(model_settings, "resolve", lambda *args, **kwargs: target)
    session = object.__new__(pi_runner.PiTaskClient)
    session.model_role = "sub"
    session.fingerprint = target.fingerprint
    session.connection = target.connection
    session.base, session.api_key, session.model = target.connection.base_url, target.connection.api_key, target.upstream_id
    session.stage, session.session_key, session.schema_name, session.schema = "authoring", "test:authoring", "try", {}
    session.include_test_script, session.max_turns = False, 1
    session.preparation_ctx, session.job_attempt = None, None
    if outcome in ("too_little_time", "recovers_after_full_timeout"):
        budget = 1.1 if outcome == "too_little_time" else 400.1
        session.preparation_ctx = SimpleNamespace(
            phase="authoring", job_id="", options={"prepare_model_timeout_seconds": 300},
            remaining=lambda **kwargs: budget - elapsed, counts={}, persist=lambda: None,
            check=lambda **kwargs: None, consume=lambda *args, **kwargs: None,
        )
    session.toolbox = SimpleNamespace(definitions=lambda **kwargs: [], _emit=lambda *args: None)
    session.model_config = {}
    session.lock = threading.RLock()
    session.condition = threading.Condition()
    session.replies = {}
    model_replies = []
    session._send_reply = lambda frame, **reply: model_replies.append(reply)

    def send_run(raw):
        if outcome == "recovers_after_full_timeout":
            assert json.loads(raw)["payload"]["model_rpc_timeout_ms"] > 907_000
        request_id = json.loads(raw)["id"]
        session._serve_model({"id": "pi-model", "payload": {"body": {"model": session.model, "input": "hello"}}})
        session.replies[request_id].put(
            {"error": "raw transport details should stay hidden"} if "error" in model_replies[-1]
            else {"result": {"text": '{"ok":true}'}}
        )

    session.socket = SimpleNamespace(send=send_run)
    if recovers:
        assert session.run("hello") == {"ok": True}
    else:
        reason = "连接模型服务超时" if outcome == "times_out" else "模型连接中断"
        with pytest.raises(BusinessError, match=f"Pi Agent 执行失败：{reason}"):
            session.run("hello")
    assert delays == [2, 5][:calls_expected - 1]
    assert len(requests) == calls_expected
    if outcome == "recovers_after_full_timeout":
        assert [timeout for _, timeout in requests] == pytest.approx([300, 98])
        assert session.preparation_ctx.counts["retries"] == 1
    assert {url for url, _ in requests} == {"https://relay.example/v1/responses"}
    assert all(later[1] < earlier[1] for earlier, later in zip(requests, requests[1:]))
    assert session.calls == 1
    with db_session() as db:
        rows = db.scalars(select(ModelCallLog).order_by(ModelCallLog.attempt_no)).all()
        usage_rows = db.scalars(select(ModelUsage).order_by(ModelUsage.id)).all()
    assert len({row.logical_call_id for row in rows}) == 1
    assert [row.attempt_no for row in rows] == list(range(1, calls_expected + 1))
    assert [row.status for row in rows] == ["failed"] * (calls_expected - 1) + [
        "succeeded" if recovers else "failed",
    ]
    assert [row.status for row in usage_rows] == [row.status for row in rows]
    assert rows[0].http_status == (200 if outcome in ("drops_after_headers", "recovers_after_full_timeout") else None)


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


def test_agent_tool_loop_always_delegates_to_pi(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.collection import preparation
    from app.llm import pi_runner

    ctx = type("Context", (), {"id": "prep-1", "pi_clients": {}})()
    monkeypatch.setattr(preparation, "current", lambda: ctx)
    captured: dict = {}

    class FakePiClient:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def run(self, prompt, *, progress_cb=None):
            captured["prompt"] = prompt
            return {"status": "ready"}

    monkeypatch.setattr(pi_runner, "PiTaskClient", FakePiClient)
    toolbox = llm_agent.ProbeToolbox(entry_url="https://example.org")

    out = llm_agent.run_agent_tool_loop(
        "Inspect site",
        toolbox=toolbox,
        schema_name="dispatch_plan",
        schema=llm_agent.DISPATCH_SCHEMA,
        include_test_script=False,
    )
    assert out == {"status": "ready"}
    assert captured["toolbox"] is toolbox
    assert captured["include_test_script"] is False
    assert ctx.pi_clients["agent:dispatch_plan"]
