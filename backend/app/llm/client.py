"""Unified OpenAI-compatible Responses / Chat Completions HTTP client with SSE assembly."""
from __future__ import annotations

import base64
import io
import json
import os
import re
import socket
import ssl
import threading
import time
from contextvars import ContextVar
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import certifi
from PIL import Image
from pydantic import BaseModel, Field

from .. import config, constants
from ..errors import BusinessError
from ..jobs import repository as job_repo
from ..usage import record_model_request, usage_context


_ENDPOINT_PREFERENCE: dict[tuple[str, str], str] = {}
_ENDPOINT_PREFERENCE_LOCK = threading.Lock()
_DEFER_FAILURE_RECORDING: ContextVar[bool] = ContextVar("defer_failure_recording", default=False)
_DEFER_OPTIONAL_STRIP: ContextVar[bool] = ContextVar("defer_optional_strip", default=False)

_UNSUPPORTED_RESPONSES_RE = re.compile(
    r"(?:not\s+implemented|unimplemented|does\s+not\s+support\s+responses|unsupported\s+endpoint|unknown\s+endpoint|invalid\s+url|no\s+route|messages\s+is\s+required)",
    re.I,
)
_OPTIONAL_CHAT_STRIP_FIELDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("reasoning_effort", re.compile(r"reasoning_effort|reasoning", re.I)),
    ("stream_options", re.compile(r"stream_options", re.I)),
)


def reset_endpoint_cache() -> None:
    with _ENDPOINT_PREFERENCE_LOCK:
        _ENDPOINT_PREFERENCE.clear()


def _is_responses_unsupported_error(code: int | None, detail: str) -> bool:
    if code in {404, 405, 501}:
        return True
    low = detail.lower()
    if code == 500 and _UNSUPPORTED_RESPONSES_RE.search(low):
        return True
    if code in {400, 422} and (
        _UNSUPPORTED_RESPONSES_RE.search(low)
        or ("/responses" in low and ("not found" in low or "unsupported" in low or "not implemented" in low))
    ):
        return True
    return False


def _extract_http_error_info(exc: BusinessError) -> tuple[int | None, str]:
    cause = exc.__cause__
    code = cause.code if isinstance(cause, HTTPError) else None
    detail = str(exc.detail)
    if code is None:
        match = re.search(r"HTTP\s+(\d{3})", detail)
        if match:
            code = int(match.group(1))
    return code, detail


def _should_defer_failure(code: int | None, detail: str) -> bool:
    if _DEFER_FAILURE_RECORDING.get() and _is_responses_unsupported_error(code, detail):
        return True
    if _DEFER_OPTIONAL_STRIP.get() and code in {400, 422}:
        return any(pattern.search(detail) for _, pattern in _OPTIONAL_CHAT_STRIP_FIELDS)
    return False


def _verified_tls_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    paths = ssl.get_default_verify_paths()
    if not (paths.cafile or paths.capath or os.getenv("SSL_CERT_FILE") or os.getenv("SSL_CERT_DIR")):
        ctx.load_verify_locations(cafile=certifi.where())
    return ctx


def _open_url(request: Request, timeout: int):
    request.add_header("User-Agent", f"VisualKnowledgeV2/{constants.APP_VERSION}")
    if request.type != "https":
        return urlopen(request, timeout=timeout)
    return urlopen(request, timeout=timeout, context=_verified_tls_context())


def connection_dropped(reason: BaseException) -> bool:
    return isinstance(reason, (ssl.SSLEOFError, ConnectionResetError, BrokenPipeError, ConnectionAbortedError))


def is_transient_error(exc: BaseException) -> bool:
    if isinstance(exc, HTTPError):
        return exc.code in {408, 425, 429, 500, 502, 503, 504}
    return isinstance(exc, (URLError, TimeoutError, socket.timeout)) or connection_dropped(exc)


def _provider_conn_error(action: str, exc: OSError) -> BusinessError:
    reason = exc.reason if isinstance(exc, URLError) else exc
    if isinstance(reason, ssl.SSLCertVerificationError):
        detail = "TLS 证书验证失败"
    elif isinstance(reason, (TimeoutError, socket.timeout)):
        detail = "连接模型服务超时"
    elif isinstance(reason, socket.gaierror):
        detail = "无法解析模型服务域名"
    elif connection_dropped(reason):
        detail = "模型连接中断"
    else:
        detail = "无法连接模型服务"
    return BusinessError(502, f"{action}失败：{detail}")


def _json_object_text(text: str) -> str:
    start = text.find("{")
    end = text.rfind("}")
    return text[start : end + 1].strip() if start >= 0 and end > start else ""


def _completion_from_stream(raw: str, action: str) -> dict[str, Any]:
    content: list[str] = []
    reasoning: list[str] = []
    usage = None
    saw_event = False
    for line in raw.splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        payload = line.removeprefix("data:").strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            event = json.loads(payload)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if isinstance(event.get("error"), dict):
            err = event["error"]
            raise BusinessError(502, f"{action}失败：{err.get('message') or '模型流返回错误'}")
        saw_event = True
        if isinstance(event.get("usage"), dict):
            usage = event["usage"]
        choices = event.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            continue
        msg = choices[0].get("message") if isinstance(choices[0].get("message"), dict) else {}
        delta = choices[0].get("delta") if isinstance(choices[0].get("delta"), dict) else {}
        final = msg.get("content") if isinstance(msg.get("content"), str) else ""
        piece = delta.get("content") if isinstance(delta.get("content"), str) else ""
        for src in (msg, delta):
            for key in ("reasoning_content", "reasoning"):
                val = src.get(key)
                if isinstance(val, str) and val:
                    reasoning.append(val)
        if final and len(final) >= len("".join(content)):
            content = [final]
        if piece:
            content.append(piece)
    text = "".join(content).strip()
    reasoned = _json_object_text("".join(reasoning))
    if not text:
        text = reasoned
    elif reasoned and not _json_object_text(text):
        try:
            parsed = json.loads(reasoned)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict) and "explanation" in parsed:
            text = reasoned
    if not saw_event or not text:
        raise BusinessError(502, f"{action}失败：模型返回的事件流没有可用内容")
    return {"choices": [{"message": {"content": text}}], "usage": usage or {}}


def _response_from_stream(raw: str, action: str) -> dict[str, Any]:
    completed = None
    output: list[Any] = []
    text: list[str] = []
    reasoning: list[str] = []
    usage = None
    saw_event = False
    for line in raw.splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        payload = line.removeprefix("data:").strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            event = json.loads(payload)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if isinstance(event.get("error"), dict):
            err = event["error"]
            raise BusinessError(502, f"{action}失败：{err.get('message') or '模型流返回错误'}")
        saw_event = True
        kind = event.get("type")
        if kind == "response.completed" and isinstance(event.get("response"), dict):
            completed = event["response"]
        elif kind == "response.failed" and isinstance(event.get("response"), dict):
            err = event["response"].get("error") or {}
            raise BusinessError(502, f"{action}失败：{err.get('message') or '模型返回失败'}")
        elif kind == "error":
            err = event.get("error") if isinstance(event.get("error"), dict) else event
            raise BusinessError(502, f"{action}失败：{err.get('message') or '模型流返回错误'}")
        elif kind == "response.output_text.delta" and isinstance(event.get("delta"), str):
            text.append(event["delta"])
        elif kind == "response.reasoning_summary_text.delta" and isinstance(event.get("delta"), str):
            reasoning.append(event["delta"])
        elif kind == "response.output_item.done" and isinstance(event.get("item"), dict):
            output.append(event["item"])
        if isinstance(event.get("usage"), dict):
            usage = event["usage"]
    if completed is not None:
        return completed
    if output or text or reasoning:
        merged_output = list(output)
        joined = "".join(text).strip()
        if joined:
            merged_output.append({"type": "message", "content": [{"type": "output_text", "text": joined}]})
        elif reasoning:
            merged_output.append({"type": "reasoning", "summary": [{"type": "summary_text", "text": "".join(reasoning)}]})
        return {"output": merged_output, "usage": usage or {}, "status": "completed"}
    if not saw_event:
        raise BusinessError(502, f"{action}失败：模型返回的事件流没有可用内容")
    raise BusinessError(502, f"{action}失败：模型未返回可用文本内容")


def response_answer(result: dict[str, Any]) -> str:
    output = result.get("output")
    if isinstance(output, list):
        texts: list[str] = []
        reasoned: list[str] = []
        for item in output:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "message":
                for part in item.get("content") or []:
                    if isinstance(part, dict) and part.get("type") in {"output_text", "text"} and isinstance(part.get("text"), str):
                        texts.append(part["text"])
            elif item.get("type") == "reasoning":
                for part in item.get("summary") or []:
                    if isinstance(part, dict) and isinstance(part.get("text"), str):
                        reasoned.append(part["text"])
        joined = "".join(texts).strip()
        if joined:
            return joined
        cand = _json_object_text("".join(reasoned))
        if cand:
            return cand
    choices = result.get("choices")
    if isinstance(choices, list) and choices:
        msg = choices[0].get("message") if isinstance(choices[0], dict) else {}
        if isinstance(msg, dict):
            content = msg.get("content")
            if isinstance(content, str) and content.strip():
                return content.strip()
            if isinstance(content, list):
                joined = "".join(str(part.get("text") or "") for part in content if isinstance(part, dict) and isinstance(part.get("text"), str)).strip()
                if joined:
                    return joined
            for key in ("reasoning_content", "reasoning"):
                val = msg.get(key)
                if isinstance(val, str) and val.strip():
                    cand = _json_object_text(val)
                    if cand:
                        return cand
    return ""


def normalized_usage(usage: Any) -> dict[str, int]:
    if not isinstance(usage, dict):
        return {"prompt_tokens": 0, "completion_tokens": 0}
    in_tok = usage.get("input_tokens") if isinstance(usage.get("input_tokens"), int) else usage.get("prompt_tokens")
    out_tok = usage.get("output_tokens") if isinstance(usage.get("output_tokens"), int) else usage.get("completion_tokens")
    return {
        "prompt_tokens": in_tok if isinstance(in_tok, int) and in_tok >= 0 else 0,
        "completion_tokens": out_tok if isinstance(out_tok, int) and out_tok >= 0 else 0,
    }


def provider_request(url: str, api_key: str, action: str, body: dict[str, Any] | None = None, *, timeout: int = 120) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json, text/event-stream"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    req = Request(url, data=data, headers=headers, method="POST" if body is not None else "GET")
    try:
        job_repo.before_external_call()
        with _open_url(req, timeout) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            raw = resp.read().decode("utf-8", errors="replace")
    except HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        try:
            detail = json.loads(err_body).get("error", {}).get("message") or err_body[:300]
        except Exception:
            detail = err_body[:300] or str(exc)
        if body is not None and not _should_defer_failure(exc.code, detail):
            record_model_request(provider=_usage_provider(url), model=str(body.get("model") or ""), usage=None, status="failed")
        raise BusinessError(502, config.redact_secrets(f"{action}失败（HTTP {exc.code}）：{detail}")) from exc
    except OSError as exc:
        if body is not None:
            record_model_request(provider=_usage_provider(url), model=str(body.get("model") or ""), usage=None, status="failed")
        raise _provider_conn_error(action, exc) from exc

    if "text/event-stream" in ctype or raw.lstrip().startswith("data:") or "\ndata:" in raw:
        try:
            if url.endswith("/responses"):
                parsed = _response_from_stream(raw, action)
            else:
                parsed = _completion_from_stream(raw, action)
        except BusinessError as exc:
            if body is not None and not _should_defer_failure(500, str(exc.detail)):
                record_model_request(provider=_usage_provider(url), model=str(body.get("model") or ""), usage=None, status="failed")
            raise
    else:
        try:
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise ValueError
        except ValueError as exc:
            if body is not None:
                record_model_request(provider=_usage_provider(url), model=str(body.get("model") or ""), usage=None, status="failed")
            raise BusinessError(502, f"{action}失败：模型返回非 JSON 内容") from exc
        if isinstance(parsed.get("error"), dict):
            err = parsed["error"]
            detail = str(err.get("message") or err.get("code") or "模型返回错误")
            if body is not None and not _should_defer_failure(500, detail):
                record_model_request(provider=_usage_provider(url), model=str(body.get("model") or ""), usage=None, status="failed")
            raise BusinessError(502, config.redact_secrets(f"{action}失败（HTTP 500）：{detail}"))
    if body is not None:
        request_status = "failed" if parsed.get("status") in {"failed", "cancelled", "incomplete"} else "succeeded"
        record_model_request(provider=_usage_provider(url), model=str(body.get("model") or ""), usage=parsed.get("usage"), status=request_status)
    return parsed


def _convert_content_parts(parts: list[Any]) -> list[dict[str, Any]]:
    converted: list[dict[str, Any]] = []
    for part in parts:
        if not isinstance(part, dict):
            continue
        ptype = str(part.get("type") or "")
        if ptype in {"input_text", "output_text", "text"}:
            text = part.get("text")
            if isinstance(text, str):
                converted.append({"type": "text", "text": text})
        elif ptype in {"input_image", "image_url"}:
            img = part.get("image_url")
            if isinstance(img, str) and img:
                converted.append({"type": "image_url", "image_url": {"url": img}})
            elif isinstance(img, dict) and img.get("url"):
                converted.append({"type": "image_url", "image_url": img})
        else:
            converted.append(part)
    return converted


def _responses_input_to_chat_messages(raw_input: Any) -> list[dict[str, Any]]:
    if isinstance(raw_input, str):
        return [{"role": "user", "content": raw_input}]
    if not isinstance(raw_input, list):
        return [{"role": "user", "content": str(raw_input or "")}]

    messages: list[dict[str, Any]] = []
    pending_tool_calls: list[dict[str, Any]] = []

    def flush_tool_calls() -> None:
        nonlocal pending_tool_calls
        if pending_tool_calls:
            messages.append({"role": "assistant", "content": None, "tool_calls": pending_tool_calls})
            pending_tool_calls = []

    for item in raw_input:
        if not isinstance(item, dict):
            continue
        itype = str(item.get("type") or "")
        if itype == "function_call":
            pending_tool_calls.append(
                {
                    "id": str(item.get("call_id") or item.get("id") or ""),
                    "type": "function",
                    "function": {
                        "name": str(item.get("name") or ""),
                        "arguments": str(item.get("arguments") or "{}"),
                    },
                }
            )
            continue
        if itype == "function_call_output":
            flush_tool_calls()
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": str(item.get("call_id") or ""),
                    "content": str(item.get("output") or ""),
                }
            )
            continue
        if itype == "reasoning":
            continue
        if "role" in item:
            flush_tool_calls()
            role = str(item.get("role") or "user")
            content = item.get("content")
            if isinstance(content, list):
                parts = _convert_content_parts(content)
                if parts and all(part.get("type") == "text" for part in parts):
                    messages.append({"role": role, "content": "".join(str(part.get("text") or "") for part in parts)})
                else:
                    messages.append({"role": role, "content": parts})
            else:
                messages.append({"role": role, "content": content if isinstance(content, str) else str(content or "")})
    flush_tool_calls()
    return messages or [{"role": "user", "content": ""}]


def _responses_body_to_chat_body(body: dict[str, Any]) -> dict[str, Any]:
    chat_body: dict[str, Any] = {
        "model": body["model"],
        "messages": _responses_input_to_chat_messages(body.get("input")),
    }
    if body.get("stream"):
        chat_body["stream"] = True
        chat_body["stream_options"] = {"include_usage": True}
    if isinstance(body.get("max_output_tokens"), int):
        chat_body["max_tokens"] = body["max_output_tokens"]
    reasoning = body.get("reasoning")
    if isinstance(reasoning, dict) and reasoning.get("effort"):
        chat_body["reasoning_effort"] = str(reasoning["effort"])

    tools = body.get("tools")
    if isinstance(tools, list) and tools:
        chat_tools: list[dict[str, Any]] = []
        for tool in tools:
            if not isinstance(tool, dict):
                continue
            if tool.get("type") == "function" and "name" in tool and "function" not in tool:
                fn = {key: tool[key] for key in ("name", "description", "parameters", "strict") if key in tool}
                chat_tools.append({"type": "function", "function": fn})
            elif tool.get("type") == "function" and isinstance(tool.get("function"), dict):
                chat_tools.append(tool)
        if chat_tools:
            chat_body["tools"] = chat_tools
            if "tool_choice" in body:
                chat_body["tool_choice"] = body["tool_choice"]

    text_cfg = body.get("text")
    fmt = text_cfg.get("format") if isinstance(text_cfg, dict) else None
    if isinstance(fmt, dict) and fmt.get("type") == "json_schema" and fmt.get("schema"):
        chat_body["response_format"] = {
            "type": "json_schema",
            "json_schema": {key: fmt[key] for key in ("name", "strict", "schema") if key in fmt},
        }
    return chat_body


def _normalize_chat_response(parsed: dict[str, Any]) -> dict[str, Any]:
    if "output" in parsed:
        return parsed
    choices = parsed.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return parsed
    msg = choices[0].get("message")
    if not isinstance(msg, dict):
        return parsed

    output: list[dict[str, Any]] = []
    tool_calls = msg.get("tool_calls")
    if isinstance(tool_calls, list):
        for tc in tool_calls:
            if not isinstance(tc, dict) or not isinstance(tc.get("function"), dict):
                continue
            fn = tc["function"]
            output.append(
                {
                    "type": "function_call",
                    "call_id": str(tc.get("id") or ""),
                    "name": str(fn.get("name") or ""),
                    "arguments": str(fn.get("arguments") or "{}"),
                }
            )
    content = msg.get("content")
    if isinstance(content, str) and content:
        output.append({"type": "message", "content": [{"type": "output_text", "text": content}]})
    elif isinstance(content, list):
        joined = "".join(str(part.get("text") or "") for part in content if isinstance(part, dict) and isinstance(part.get("text"), str))
        if joined:
            output.append({"type": "message", "content": [{"type": "output_text", "text": joined}]})

    if not output:
        return parsed
    return {**parsed, "output": output}


def _call_chat_completions_with_fallback(
    base: str,
    api_key: str,
    action: str,
    body: dict[str, Any],
    *,
    timeout: int,
) -> dict[str, Any]:
    chat_body = _responses_body_to_chat_body(body)
    url = base + "/chat/completions"
    for _ in range(len(_OPTIONAL_CHAT_STRIP_FIELDS) + 1):
        has_optional = any(field in chat_body for field, _ in _OPTIONAL_CHAT_STRIP_FIELDS)
        token = _DEFER_OPTIONAL_STRIP.set(has_optional)
        try:
            res = provider_request(url, api_key, action, chat_body, timeout=timeout)
            return _normalize_chat_response(res)
        except BusinessError as exc:
            code, detail = _extract_http_error_info(exc)
            stripped = False
            if code in {400, 422}:
                for field, pattern in _OPTIONAL_CHAT_STRIP_FIELDS:
                    if field in chat_body and pattern.search(detail):
                        chat_body.pop(field, None)
                        stripped = True
                        break
            if not stripped:
                raise
        finally:
            _DEFER_OPTIONAL_STRIP.reset(token)
    raise BusinessError(502, f"{action}失败：Chat Completions 参数兼容重试失败")


def responses_request_with_fallback(
    base: str,
    api_key: str,
    action: str,
    body: dict[str, Any],
    *,
    timeout: int = 120,
) -> dict[str, Any]:
    clean_base = base.rstrip("/")
    cache_key = (usage_provider(clean_base), str(body.get("model") or "").strip())
    with _ENDPOINT_PREFERENCE_LOCK:
        preferred = _ENDPOINT_PREFERENCE.get(cache_key)

    if preferred == "chat_completions":
        try:
            return _call_chat_completions_with_fallback(clean_base, api_key, action, body, timeout=timeout)
        except BusinessError as exc:
            code, detail = _extract_http_error_info(exc)
            if not _is_responses_unsupported_error(code, detail):
                raise
            with _ENDPOINT_PREFERENCE_LOCK:
                _ENDPOINT_PREFERENCE.pop(cache_key, None)

    token = _DEFER_FAILURE_RECORDING.set(True)
    try:
        res = provider_request(clean_base + "/responses", api_key, action, body, timeout=timeout)
        with _ENDPOINT_PREFERENCE_LOCK:
            _ENDPOINT_PREFERENCE[cache_key] = "responses"
        return res
    except BusinessError as exc:
        code, detail = _extract_http_error_info(exc)
        if not _is_responses_unsupported_error(code, detail):
            raise
    finally:
        _DEFER_FAILURE_RECORDING.reset(token)

    res = _call_chat_completions_with_fallback(clean_base, api_key, action, body, timeout=timeout)
    with _ENDPOINT_PREFERENCE_LOCK:
        _ENDPOINT_PREFERENCE[cache_key] = "chat_completions"
    return res


def _usage_provider(url: str) -> str:
    return usage_provider(url)


def usage_provider(url: str) -> str:
    from urllib.parse import urlsplit

    parsed = urlsplit(url)
    path = parsed.path.rstrip("/")
    for endpoint in ("/responses", "/chat/completions", "/models"):
        if path.endswith(endpoint):
            path = path[: -len(endpoint)].rstrip("/")
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{path}"


class ModelLookupInput(BaseModel):
    base_url: str = Field(default="", max_length=2000)
    api_key: str = Field(default="", max_length=8192)
    clear_api_key: bool = False


class ModelTestInput(ModelLookupInput):
    model: str = Field(default="", max_length=200)
    sub_agent_model: str = Field(default="", max_length=200)
    reasoning_effort: config.ReasoningEffort | str = ""


def _resolve_connection(kind: str, payload: ModelLookupInput) -> tuple[str, str]:
    if payload.clear_api_key:
        raise BusinessError(422, "请填写 API Key 后再执行操作")
    saved = config.profile(kind)
    raw_base = payload.base_url.strip() or (config.profile("vision")["base_url"] if kind == "audit" else "")
    base = config.provider_base_url(raw_base)
    key = payload.api_key.strip()
    if not key:
        if kind == "audit" and not payload.api_key.strip():
            key = config.effective_audit_profile()["_api_key"]
        elif saved["api_key"] and config._same_provider(base, saved["base_url"]):
            key = saved["api_key"]
    if not key:
        raise BusinessError(422, "请填写 API Key")
    return base, key


def model_catalog(kind: str, payload: ModelLookupInput) -> tuple[str, list[dict[str, Any]]]:
    if kind not in {"agent", "vision", "audit"}:
        raise BusinessError(404, "未知模型类型")
    base, key = _resolve_connection(kind, payload)
    result = provider_request(base + "/models", key, "获取模型列表", None, timeout=30)
    raw = result.get("data")
    if not isinstance(raw, list):
        return usage_provider(base), []
    models = {}
    for item in raw:
        if isinstance(item, dict) and item.get("id"):
            model_id = str(item["id"]).strip()
            if model_id:
                models.setdefault(model_id, {**item, "id": model_id})
    return usage_provider(base), [models[key] for key in sorted(models)]


def list_models(kind: str, payload: ModelLookupInput) -> dict[str, Any]:
    _, models = model_catalog(kind, payload)
    return {"models": [{"id": item["id"]} for item in models]}


def test_model_config(kind: str, payload: ModelTestInput) -> dict[str, Any]:
    if kind not in {"agent", "vision", "audit"}:
        raise BusinessError(404, "未知模型类型")
    base, key = _resolve_connection(kind, payload)
    model = payload.model.strip() or (config.effective_audit_profile()["effective_model"] if kind == "audit" else "")
    if not model:
        raise BusinessError(422, "请先填写模型 ID")
    effort = (
        payload.reasoning_effort.strip()
        if payload.reasoning_effort
        else (config.agent_reasoning_effort() if kind == "agent" else config.vision_reasoning_effort())
    )
    if kind == "agent":
        body = {
            "model": model,
            "input": "Reply strictly with JSON: {\"ok\": true}",
            "store": False,
            "max_output_tokens": 500,
            "reasoning": {"effort": effort or "high"},
        }
        res = responses_request_with_fallback(base, key, "测试 Agent 模型", body, timeout=45)
        if not response_answer(res):
            raise BusinessError(502, "Agent 模型测试未返回文本内容")
        suffix = "（Chat Completions 兼容）" if res.get("choices") else ""
        return {"ok": True, "message": f"Agent 模型 {model} 连接正常{suffix}"}

    img = Image.new("RGB", (64, 64), (240, 244, 248))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    body = {
        "model": model,
        "stream": True,
        "store": False,
        "max_output_tokens": 500,
        "reasoning": {"effort": effort or "high"},
        "input": [
            {
                "role": "user",
                "content": [
                    {"type": "input_text", "text": "Reply strictly with JSON: {\"ok\": true}"},
                    {"type": "input_image", "image_url": f"data:image/jpeg;base64,{b64}"},
                ],
            }
        ],
    }
    res = responses_request_with_fallback(base, key, f"测试 {kind} 模型", body, timeout=60)
    if not response_answer(res):
        raise BusinessError(502, f"{kind} 模型测试未返回文本内容")
    suffix = "（Chat Completions 兼容）" if res.get("choices") else ""
    return {"ok": True, "message": f"模型 {model} 图像理解连接正常{suffix}"}
