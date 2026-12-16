"""User-initiated checks for the model currently bound to each task."""
from __future__ import annotations

import base64
import io
import json
import re
import secrets

from PIL import Image, ImageDraw
from pydantic import ValidationError

from .. import config, model_settings
from ..db import utcnow
from ..errors import BusinessError
from ..usage import model_call_chain, usage_context
from . import client

_COLORS = {
    "red": (215, 32, 46), "green": (30, 150, 55), "blue": (28, 86, 223),
    "yellow": (245, 210, 30), "purple": (142, 53, 175),
}


def fetch_catalog(provider_id: str) -> dict:
    catalog = model_settings.load()
    conn = catalog.connection(provider_id)
    if not conn.enabled or not conn.api_key:
        raise BusinessError(422, "请先保存此连接的 API Key")
    _, raw_models = client.provider_catalog(config.provider_base_url(conn.base_url), conn.api_key)
    models = []
    for item in raw_models:
        architecture = item.get("architecture")
        architecture = architecture if isinstance(architecture, dict) else {}
        inputs = architecture.get("input_modalities")
        outputs = architecture.get("output_modalities")
        kind = item.get("model_type") or item.get("type")
        parameters = item.get("supported_parameters")
        limit = item.get("context_length")
        name = item.get("name")
        try:
            details = model_settings.ModelDetails(
                upstream_id=item["id"],
                name=name[:200] if isinstance(name, str) and name != item["id"] else "",
                model_type=kind if kind in ("chat", "image", "embedding") else "chat",
                input_modalities=[value for value in inputs if value in ("text", "image")] if isinstance(inputs, list) else None,
                output_modalities=[value for value in outputs if value in ("text", "image")] if isinstance(outputs, list) else None,
                tools=True if isinstance(parameters, list) and "tools" in parameters else None,
                reasoning=True if isinstance(parameters, list) and "reasoning" in parameters else None,
                context_length=limit if type(limit) is int and 0 < limit <= 100_000_000 else None,
            )
        except ValidationError:
            continue
        models.append(details.model_dump())
    return {"revision": catalog.settings.revision, "models": models}


def _answer(response: dict) -> dict:
    text = client.response_answer(response).strip()
    cleaned = re.sub(r"^\x60\x60\x60(?:json)?\s*|\s*\x60\x60\x60$", "", text, flags=re.I)
    try:
        parsed = json.loads(cleaned)
    except ValueError as exc:
        raise BusinessError(502, "输出不是可解析的 JSON 对象") from exc
    if not isinstance(parsed, dict):
        raise BusinessError(502, "输出不是可解析的 JSON 对象")
    return parsed


def _check_agent(request) -> None:
    argument = secrets.randbelow(999) + 1
    name = "read_check_value"
    schema = {"type": "object", "properties": {"value": {"type": "string"}},
              "required": ["value"], "additionalProperties": False}
    tool = {"type": "function", "name": name, "description": "Read a temporary verification value.",
            "parameters": {"type": "object", "properties": {"number": {"type": "integer"}},
                           "required": ["number"], "additionalProperties": False}, "strict": False}
    prompt = {"role": "user", "content": f"Call {name} with number {argument}. Then return the tool's value as JSON."}
    body = {
        "input": [prompt], "tools": [tool], "tool_choice": "auto",
        "text": {"format": {"type": "json_schema", "name": "connection_check", "strict": True, "schema": schema}},
    }
    response = request(body)
    outputs = response.get("output")
    outputs = outputs if isinstance(outputs, list) else []
    calls = [item for item in outputs if isinstance(item, dict) and item.get("type") == "function_call"]
    if len(calls) != 1 or calls[0].get("name") != name or not isinstance(calls[0].get("call_id"), str) or not calls[0]["call_id"]:
        raise BusinessError(502, "模型未返回预期的工具调用")
    try:
        args = json.loads(calls[0].get("arguments", ""))
    except (TypeError, ValueError) as exc:
        raise BusinessError(502, "工具参数不是有效 JSON") from exc
    if not isinstance(args, dict) or set(args) != {"number"} or type(args["number"]) is not int or args["number"] != argument:
        raise BusinessError(502, "工具参数与指令不符")
    expected = {"value": secrets.token_hex(8)}
    output = {"type": "function_call_output", "call_id": calls[0]["call_id"], "output": json.dumps(expected)}
    answer = _answer(request({**body, "input": [prompt, *outputs, output]}))
    if set(answer) != {"value"} or not isinstance(answer["value"], str):
        raise BusinessError(502, "工具回传后的输出结构不符")
    if answer != expected:
        raise BusinessError(502, "模型未正确使用工具返回值")


def _test_image() -> tuple[str, list[str]]:
    colors = secrets.SystemRandom().sample(list(_COLORS), 4)
    img = Image.new("RGB", (384, 104), "white")
    draw = ImageDraw.Draw(img)
    for index, color in enumerate(colors):
        left = 16 + 92 * index
        draw.rectangle((left, 19, left + 74, 85), fill=_COLORS[color])
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii"), colors


def _check_image(request) -> None:
    image_url, expected = _test_image()
    response = request({
        "stream": True,
        "input": [{"role": "user", "content": [
            {"type": "input_text", "text": 'Read the four colored squares from left to right. Return only a JSON object with a single key "colors", an array of four English color names chosen from red, green, blue, yellow, purple.'},
            {"type": "input_image", "image_url": image_url},
        ]}],
    })
    answer = _answer(response)
    colors = answer.get("colors")
    if set(answer) != {"colors"} or not isinstance(colors, list) or len(colors) != 4 or any(not isinstance(color, str) for color in colors):
        raise BusinessError(502, "图像答案的 JSON 结构不符")
    if [color.strip().lower() for color in colors] != expected:
        raise BusinessError(502, "模型识别的颜色与测试图片不符")


@model_call_chain()
def run(role: model_settings.Role, revision: int) -> dict:
    catalog = model_settings.load()
    if catalog.settings.revision != revision:
        raise BusinessError(409, "模型配置已更新，请重新载入后再测试")
    target = catalog.targets[role]
    conn = target.require_connection(role)
    started = utcnow()
    protocols: list[client.Protocol] = []

    def observe(protocol: client.Protocol) -> None:
        if not protocols or protocols[-1] != protocol:
            protocols.append(protocol)

    def request(body: dict) -> dict:
        response = client.responses_request_with_fallback(
            conn.base_url, conn.api_key, f"{model_settings.LABELS[role]}用途测试",
            {**body, "model": target.upstream_id, "store": False, "max_output_tokens": 2048,
             "reasoning": {"effort": target.reasoning_effort}},
            timeout=45, on_protocol=observe,
        )
        if response.get("status") in ("failed", "cancelled", "incomplete"):
            raise BusinessError(502, "模型未完成测试请求")
        return response

    ok = False
    with usage_context(stage=f"connection_test_{role}", connection=conn):
        try:
            if role in ("main", "sub"):
                _check_agent(request)
                message = "工具调用和结果回传验证通过"
            else:
                _check_image(request)
                message = "图片理解和结构化输出验证通过"
            ok = True
        except BusinessError as exc:
            message = config.redact_secrets(str(exc.detail), conn.api_key)[:500]
    result = model_settings.CheckResult(
        fingerprint=target.fingerprint, started_at=started, checked_at=utcnow(),
        ok=ok, protocols=protocols, message=message,
    )
    return model_settings.record_check(role, revision, target, result)
