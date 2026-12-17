"""Unified OpenAI-compatible Responses / Chat Completions HTTP client with SSE assembly."""
from __future__ import annotations

import json
import os
import re
import socket
import ssl
import threading
import time
from collections.abc import Callable, Iterable
from hashlib import sha256
from typing import Any, Literal
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import certifi

from .. import config, constants
from ..errors import BusinessError
from ..jobs import repository as job_repo
from ..usage import begin_model_call, finish_model_call, model_call_chain


Protocol = Literal["responses", "chat_completions"]
_ENDPOINT_PREFERENCE: dict[tuple[str, str, bytes], Protocol] = {}
_ENDPOINT_PREFERENCE_LOCK = threading.Lock()
_RETRY_DELAYS = (2, 5)


_UNSUPPORTED_RESPONSES_RE = re.compile(
    r"(?:not\s+implemented|unimplemented|does\s+not\s+support\s+responses|unsupported\s+endpoint|unknown\s+endpoint|invalid\s+url|no\s+route|messages\s+is\s+required)",
    re.I,
)
_UNSUPPORTED_STREAM_RE = re.compile(
    r"(?:\bstream(?:ing)?\b.{0,40}(?:not supported|unsupported|not allowed)|"
    r"(?:unknown|unsupported|unrecognized)\s+(?:field|parameter)\s*[:=]?\s*['\"]?stream\b)",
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


class ProviderTransportError(BusinessError):
    def __init__(self, action: str, reason: str, *, retryable: bool = False):
        super().__init__(502, f"{action}失败：{reason}")
        self.reason = reason
        self.retryable = retryable


def _provider_conn_error(action: str, exc: OSError, *, before_response: bool) -> ProviderTransportError:
    reason = exc.reason if isinstance(exc, URLError) else exc
    if isinstance(reason, ssl.SSLCertVerificationError):
        detail = "TLS 证书验证失败"
    elif isinstance(reason, (TimeoutError, socket.timeout)):
        detail = "连接模型服务超时（收到响应头前）" if before_response else "读取模型响应超时（已收到响应头）"
    elif isinstance(reason, socket.gaierror):
        detail = "无法解析模型服务域名"
    elif connection_dropped(reason):
        detail = "模型连接中断"
    else:
        detail = "无法连接模型服务"
    return ProviderTransportError(action, detail, retryable=connection_dropped(reason) or isinstance(reason, TimeoutError))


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


def _response_from_stream(
    lines: Iterable[str], action: str, *, require_terminal: bool = False, deadline: float | None = None,
) -> dict[str, Any]:
    completed = None
    output: list[Any] = []
    text: list[str] = []
    reasoning: list[str] = []
    usage = None
    saw_event = False
    for line in lines:
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("Responses stream exceeded its deadline")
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
        if isinstance(event.get("response"), dict) and (
            kind == "response.completed" or (require_terminal and kind == "response.incomplete")
        ):
            completed = event["response"]
            if require_terminal:
                return {**completed, "status": kind.removeprefix("response.")}
        elif kind == "response.failed" and isinstance(event.get("response"), dict):
            err = event["response"].get("error") or {}
            raise BusinessError(502, f"{action}失败：{err.get('message') or '模型返回失败'}")
        elif kind == "error":
            err = event.get("error") if isinstance(event.get("error"), dict) else event
            raise BusinessError(502, f"{action}失败：{err.get('message') or '模型流返回错误'}")
        elif require_terminal:
            # A partial model turn must never be passed to Pi as a tool call or final answer.
            continue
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
    if require_terminal:
        raise ProviderTransportError(action, "模型响应流在完成前中断", retryable=True)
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


@model_call_chain()
def provider_request(
    url: str, api_key: str, action: str, body: dict[str, Any] | None = None,
    *, timeout: float = 120, require_response_event: bool = False,
) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json, text/event-stream"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    from ..collection.preparation import bounded_timeout
    timeout = bounded_timeout(timeout)
    req = Request(url, data=data, headers=headers, method="POST" if body is not None else "GET")
    call_id = begin_model_call(provider=_usage_provider(url), model=str(body.get("model") or ""), endpoint=url, action=action, request_payload=body, secrets=(api_key,)) if body is not None else None
    started = time.monotonic()
    raw = ""
    parsed: dict[str, Any] = {}
    streamed_response = False
    http_status = None
    try:
        try:
            # The durable started row must exist before lease fencing and before
            # any outbound network activity, so even a lost lease is auditable.
            job_repo.before_external_call()
            with _open_url(req, timeout) as resp:
                http_status = getattr(resp, "status", 200)
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if require_response_event and "text/event-stream" in ctype:
                    parsed = _response_from_stream(
                        (line.decode("utf-8", errors="replace") for line in resp),
                        action, require_terminal=True, deadline=started + timeout,
                    )
                    streamed_response = True
                else:
                    raw = resp.read().decode("utf-8", errors="replace")
        except HTTPError as exc:
            http_status = exc.code
            raw = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            try:
                parsed = json.loads(raw)
                if not isinstance(parsed, dict):
                    parsed = {"error_response": parsed}
                detail = parsed.get("error", {}).get("message") or raw[:300]
            except Exception:
                parsed = {"error_response": raw[:3000]}
                detail = raw[:300] or str(exc)
            raise BusinessError(502, config.redact_secrets(f"{action}失败（HTTP {exc.code}）：{detail}", api_key)) from exc
        except OSError as exc:
            raise _provider_conn_error(action, exc, before_response=http_status is None) from exc
        if not streamed_response and ("text/event-stream" in ctype or raw.lstrip().startswith("data:") or "\ndata:" in raw):
            parsed = (
                _response_from_stream(raw.splitlines(), action, require_terminal=require_response_event)
                if url.endswith("/responses") else _completion_from_stream(raw, action)
            )
        elif not streamed_response:
            try:
                parsed = json.loads(raw)
                if not isinstance(parsed, dict):
                    raise ValueError
            except ValueError as exc:
                raise BusinessError(502, f"{action}失败：模型返回非 JSON 内容") from exc
            if isinstance(parsed.get("error"), dict):
                err = parsed["error"]
                detail = str(err.get("message") or err.get("code") or "模型返回错误")
                raise BusinessError(502, config.redact_secrets(f"{action}失败（HTTP 500）：{detail}", api_key))
    except BaseException as exc:
        if call_id is not None:
            status = "interrupted" if isinstance(exc, (KeyboardInterrupt, SystemExit, job_repo.LeaseLost)) else "failed"
            cause = exc.__cause__
            error_type = type(getattr(cause, "reason", None) or cause or exc).__name__
            finish_model_call(call_id, status=status, raw_response=raw, response_payload=parsed, usage=parsed.get("usage") if isinstance(parsed, dict) else None, http_status=http_status, error_type=error_type, error_detail=str(getattr(exc, "detail", exc)), duration_ms=int((time.monotonic() - started) * 1000), secrets=(api_key,))
        raise
    if call_id is not None:
        status = {"failed": "failed", "cancelled": "interrupted", "incomplete": "incomplete"}.get(str(parsed.get("status")), "succeeded")
        finish_model_call(call_id, status=status, raw_response=raw, response_payload=parsed, usage=parsed.get("usage"), http_status=http_status, duration_ms=int((time.monotonic() - started) * 1000), secrets=(api_key,))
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
    action: str,
    body: dict[str, Any],
    *,
    send: Callable[[str, dict[str, Any]], dict[str, Any]],
) -> dict[str, Any]:
    chat_body = _responses_body_to_chat_body(body)
    url = base + "/chat/completions"
    for _ in range(len(_OPTIONAL_CHAT_STRIP_FIELDS) + 1):
        try:
            res = send(url, chat_body)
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
    raise BusinessError(502, f"{action}失败：Chat Completions 参数兼容重试失败")


def retry_window_seconds(attempt_timeout: float) -> float:
    return attempt_timeout * (1 + len(_RETRY_DELAYS)) + sum(_RETRY_DELAYS)


@model_call_chain()
def responses_request_with_fallback(
    base: str,
    api_key: str,
    action: str,
    body: dict[str, Any],
    *,
    timeout: float = 120,
    attempt_timeout: float | None = None,
    on_protocol: Callable[[Protocol], None] | None = None,
    retry_disconnect: bool = False,
    on_retry: Callable[[int], None] | None = None,
    stream_responses: bool = False,
) -> dict[str, Any]:
    clean_base = base.rstrip("/")
    cache_key = (usage_provider(clean_base), str(body.get("model") or "").strip(), sha256(api_key.encode()).digest())
    with _ENDPOINT_PREFERENCE_LOCK:
        preferred = _ENDPOINT_PREFERENCE.get(cache_key)

    retries = 0
    deadline = time.monotonic() + timeout if retry_disconnect else None

    def send(url: str, request_body: dict[str, Any], *, require_event: bool = False) -> dict[str, Any]:
        nonlocal retries
        options = {"require_response_event": True} if require_event else {}
        if deadline is None:
            return provider_request(url, api_key, action, request_body, timeout=timeout, **options)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProviderTransportError(action, "连接模型服务超时")
            try:
                request_timeout = min(remaining, attempt_timeout) if attempt_timeout is not None else remaining
                return provider_request(url, api_key, action, request_body, timeout=request_timeout, **options)
            except ProviderTransportError as exc:
                if not exc.retryable or retries >= len(_RETRY_DELAYS):
                    raise
                delay = _RETRY_DELAYS[retries]
                if deadline - time.monotonic() < delay + 1:
                    raise
                retries += 1
                if on_retry:
                    on_retry(retries)
                time.sleep(delay)

    if preferred == "chat_completions":
        try:
            if on_protocol:
                on_protocol("chat_completions")
            return _call_chat_completions_with_fallback(clean_base, action, body, send=send)
        except BusinessError as exc:
            code, detail = _extract_http_error_info(exc)
            if not _is_responses_unsupported_error(code, detail):
                raise
            with _ENDPOINT_PREFERENCE_LOCK:
                _ENDPOINT_PREFERENCE.pop(cache_key, None)

    try:
        if on_protocol:
            on_protocol("responses")
        url = clean_base + "/responses"
        if stream_responses:
            try:
                res = send(url, {**body, "stream": True}, require_event=True)
            except BusinessError as exc:
                code, detail = _extract_http_error_info(exc)
                if code not in (400, 422) or not _UNSUPPORTED_STREAM_RE.search(detail):
                    raise
                res = send(url, body)
        else:
            res = send(url, body)
        with _ENDPOINT_PREFERENCE_LOCK:
            _ENDPOINT_PREFERENCE[cache_key] = "responses"
        return res
    except BusinessError as exc:
        code, detail = _extract_http_error_info(exc)
        if not _is_responses_unsupported_error(code, detail):
            raise

    if on_protocol:
        on_protocol("chat_completions")
    res = _call_chat_completions_with_fallback(clean_base, action, body, send=send)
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


def provider_catalog(base: str, key: str) -> tuple[str, list[dict[str, Any]]]:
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
