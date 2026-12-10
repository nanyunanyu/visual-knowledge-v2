"""Unified OpenAI-compatible Responses / Chat Completions HTTP client with SSE assembly."""
from __future__ import annotations

import base64
import io
import json
import os
import re
import socket
import ssl
import time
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
        if isinstance(msg, dict) and isinstance(msg.get("content"), str):
            return msg["content"].strip()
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
        if body is not None:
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
        except BusinessError:
            if body is not None:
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
    if body is not None:
        request_status = "failed" if parsed.get("status") in {"failed", "cancelled", "incomplete"} else "succeeded"
        record_model_request(provider=_usage_provider(url), model=str(body.get("model") or ""), usage=parsed.get("usage"), status=request_status)
    return parsed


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
        res = provider_request(base + "/responses", key, "测试 Agent 模型", body, timeout=45)
        if not response_answer(res):
            raise BusinessError(502, "Agent 模型测试未返回文本内容")
        return {"ok": True, "message": f"Agent 模型 {model} 连接正常"}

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
    res = provider_request(base + "/responses", key, f"测试 {kind} 模型", body, timeout=60)
    if not response_answer(res):
        raise BusinessError(502, f"{kind} 模型测试未返回文本内容")
    return {"ok": True, "message": f"模型 {model} 图像理解连接正常"}
