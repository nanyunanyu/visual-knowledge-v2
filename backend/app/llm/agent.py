"""Agent tool-calling runner for site mapping, script authoring, and web discovery."""
from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from typing import Any

from .. import config
from ..collection import sandbox_client
from ..errors import BusinessError
from ..usage import model_call_chain, usage_context
from . import client as llm_client


def object_schema(**properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


SITE_MANIFEST_SCHEMA = object_schema(
    status={"type": "string", "enum": ["ready", "manual", "no_images"]},
    site_kind={"type": "string", "enum": ["html_gallery", "spa_json", "mediawiki_api", "rest_api", "sitemap", "mixed", "unknown"]},
    estimated_total={"type": "integer"},
    two_hop_detail={"type": "boolean"},
    description_strategy={
        **object_schema(
            supported={"type": "boolean"},
            source_kinds={"type": "array", "items": {"type": "string"}},
            match_rule={"type": "string"},
            two_hop_required={"type": "boolean"},
            notes={"type": "string"},
        ),
        "type": ["object", "null"],
        "description": "逐图说明提取策略；未评估时返回 null。",
    },
    strategy_summary={"type": "string"},
    media_hosts={"type": "array", "items": {"type": "string"}},
    scopes={
        "type": "array",
        "items": object_schema(
            scope_key={"type": "string"},
            label={"type": "string"},
            entry_url={"type": "string"},
            estimated_items={"type": "integer"},
        ),
    },
    notes={"type": "string"},
)

SCRIPT_AUTHOR_SCHEMA = object_schema(
    status={"type": "string", "enum": ["ready", "manual", "no_images"]},
    strategy_summary={"type": "string"},
    script_code={"type": "string"},
    media_hosts={"type": "array", "items": {"type": "string"}},
    notes={"type": "string"},
)

DISPATCH_SCHEMA = object_schema(
    summary={"type": "string"},
    source_order={"type": "array", "items": {"type": "string"}},
)


class ProbeToolbox:
    """Bounded probe & dry-run tool executor for Agent function-calling loops."""

    MAX_PROBES = 16
    MAX_TESTS = 6

    def __init__(
        self,
        *,
        entry_url: str,
        credentials: dict[str, Any] | None = None,
        progress_cb: Callable[..., None] | None = None,
        stage: str = "agent",
    ):
        self.entry_url = entry_url
        self.credentials = credentials or {}
        self.progress_cb = progress_cb
        self.stage = stage
        self.current_turn = 0
        self.max_turns = 22
        self.probe_calls = 0
        self.test_calls = 0
        self.visited_urls: list[str] = []
        self.last_passing_script = ""

    def _emit(self, detail: str, tool: str) -> None:
        if not self.progress_cb:
            return
        self.progress_cb(
            self.stage,
            detail,
            self.current_turn or None,
            self.max_turns or None,
            {
                "turn": self.current_turn,
                "max_turns": self.max_turns,
                "probe_calls": self.probe_calls,
                "test_calls": self.test_calls,
                "tool": tool,
            },
        )

    def definitions(self, *, include_test_script: bool) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = [
            {
                "type": "function",
                "name": "probe_http",
                "description": "Fetch an HTTP(S) URL via isolated sandbox and inspect HTML/JSON/XML structure, links, pagination, embedded scripts, and total count hints.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "url": {"type": "string"},
                        "method": {"type": "string", "enum": ["GET", "POST"], "default": "GET"},
                        "headers": {"type": "object", "additionalProperties": {"type": "string"}},
                        "body": {"type": "string"},
                    },
                    "required": ["url"],
                    "additionalProperties": False,
                },
                "strict": False,
            },
            {
                "type": "function",
                "name": "probe_browser",
                "description": "Render a webpage in sandboxed headless Chromium to capture XHR/Fetch JSON endpoints, pagination controls, and rendered images.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "url": {"type": "string"},
                        "wait_ms": {"type": "integer", "default": 2000},
                        "scroll_steps": {"type": "integer", "default": 1},
                        "click_selector": {"type": "string"},
                    },
                    "required": ["url"],
                    "additionalProperties": False,
                },
                "strict": False,
            },
        ]
        if include_test_script:
            tools.append(
                {
                    "type": "function",
                    "name": "test_collector_script",
                    "description": "Dry-run a candidate Python script defining def collect(ctx): in sandbox and verify sample JPEG/PNG downloads.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "script_code": {"type": "string"},
                            "entry_url": {"type": "string"},
                            "cursor": {"type": "string", "default": ""},
                            "max_pages": {"type": "integer", "default": 2},
                            "max_items": {"type": "integer", "default": 12},
                        },
                        "required": ["script_code", "entry_url"],
                        "additionalProperties": False,
                    },
                    "strict": False,
                }
            )
        return tools

    def call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        creds_headers = self.credentials.get("headers") if isinstance(self.credentials.get("headers"), dict) else {}
        creds_cookies = str(self.credentials.get("cookies") or "")

        if name == "probe_http":
            if self.probe_calls >= self.MAX_PROBES:
                return {"error": f"已达到探测次数上限（{self.MAX_PROBES} 次），请基于已有发现输出最终结果"}
            self.probe_calls += 1
            url = str(args.get("url") or self.entry_url)
            self.visited_urls.append(url)
            self._emit(f"正在 HTTP 探测结构（{self.probe_calls}/{self.MAX_PROBES}）：{url[:80]}", "probe_http")
            return sandbox_client.probe_http(
                url,
                method=str(args.get("method") or "GET"),
                headers={**creds_headers, **(args.get("headers") or {})},
                body=args.get("body"),
                cookies=creds_cookies,
            )

        if name == "probe_browser":
            if self.probe_calls >= self.MAX_PROBES:
                return {"error": f"已达到探测次数上限（{self.MAX_PROBES} 次），请基于已有发现输出最终结果"}
            self.probe_calls += 1
            url = str(args.get("url") or self.entry_url)
            self.visited_urls.append(url)
            self._emit(f"正在浏览器渲染探测（{self.probe_calls}/{self.MAX_PROBES}）：{url[:80]}", "probe_browser")
            return sandbox_client.probe_browser(
                url,
                wait_ms=int(args.get("wait_ms") or 2000),
                scroll_steps=int(args.get("scroll_steps") or 1),
                click_selector=str(args.get("click_selector") or ""),
                headers=creds_headers,
                cookies=creds_cookies,
            )

        if name == "test_collector_script":
            if self.test_calls >= self.MAX_TESTS:
                return {"error": f"已达到试跑次数上限（{self.MAX_TESTS} 次），请返回最终脚本结果"}
            self.test_calls += 1
            code = str(args.get("script_code") or "")
            self._emit(f"正在沙盒试跑候选脚本（第 {self.test_calls}/{self.MAX_TESTS} 次）...", "test_collector_script")
            res = sandbox_client.run_script(
                code,
                entry_url=str(args.get("entry_url") or self.entry_url),
                cursor=str(args.get("cursor") or ""),
                max_pages=min(max(1, int(args.get("max_pages") or 2)), 4),
                max_items=min(max(1, int(args.get("max_items") or 12)), 20),
                mode="trial",
                headers=creds_headers,
                cookies=creds_cookies,
                timeout_seconds=90,
                verify_trial_samples=True,
            )
            valid_samples = [c for c in res.get("trial_checks") or [] if c.get("valid")]
            if valid_samples:
                self.last_passing_script = code
            return {
                "ok": res.get("ok"),
                "item_count": res.get("item_count"),
                "page_count": res.get("page_count"),
                "done": res.get("done"),
                "gates": res.get("gates"),
                "errors": res.get("errors"),
                "valid_sample_count": len(valid_samples),
                "trial_checks": res.get("trial_checks", [])[:5],
                "sample_items": [ev for ev in res.get("events", []) if ev.get("event") == "item"][:5],
                "stderr": (res.get("stderr") or "")[-1000:],
            }
        raise ValueError(f"Unknown tool: {name}")


def _parse_json_answer(raw: str) -> dict[str, Any]:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.I)
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise ValueError("JSON root must be an object")
    return parsed


@model_call_chain()
def run_agent_tool_loop(
    prompt: str,
    *,
    schema_name: str,
    schema: dict[str, Any],
    toolbox: ProbeToolbox,
    include_test_script: bool,
    model_role: str = "sub",
    max_turns: int = 22,
    progress_cb: Callable[..., None] | None = None,
    stage: str = "",
) -> dict[str, Any]:
    prof = config.profile("agent")
    if not prof["api_key"]:
        raise BusinessError(503, "请先在设置页配置 Agent API Key")
    model = prof["sub_agent_model"] if model_role == "sub" else prof["main_agent_model"]
    if not model:
        model = prof["main_agent_model"] or prof["sub_agent_model"]
    if not model:
        raise BusinessError(503, "请先在设置页配置 Agent 模型 ID")

    base = config.provider_base_url(prof["base_url"])
    effort = config.agent_reasoning_effort()
    tools = toolbox.definitions(include_test_script=include_test_script)
    conversation: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
    cb = progress_cb or toolbox.progress_cb
    effective_stage = stage or toolbox.stage
    action_label = "AI 脚本编写" if include_test_script else "AI 结构盘点"

    for turn in range(1, max_turns + 1):
        toolbox.current_turn = turn
        toolbox.max_turns = max_turns
        if cb:
            extra = f"，试跑 {toolbox.test_calls} 次" if include_test_script else ""
            cb(
                effective_stage,
                f"{action_label}第 {turn}/{max_turns} 轮推理中（已探测 {toolbox.probe_calls} 次{extra}）...",
                turn,
                max_turns,
                {
                    "turn": turn,
                    "max_turns": max_turns,
                    "probe_calls": toolbox.probe_calls,
                    "test_calls": toolbox.test_calls,
                },
            )
        body = {
            "model": model,
            "input": conversation,
            "tools": tools,
            "tool_choice": "auto",
            "store": False,
            "max_output_tokens": 16000,
            "reasoning": {"effort": effort},
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": schema_name,
                    "strict": True,
                    "schema": schema,
                }
            },
        }
        with usage_context(stage=effective_stage):
            result = llm_client.responses_request_with_fallback(base, prof["api_key"], f"Agent {schema_name}", body, timeout=180)
        output = result.get("output") or []
        calls = [item for item in output if isinstance(item, dict) and item.get("type") == "function_call"]
        if calls:
            conversation.extend(output)
            for call in calls:
                name = str(call.get("name") or "")
                try:
                    args = json.loads(call.get("arguments") or "{}")
                except ValueError:
                    args = {}
                try:
                    tool_out = toolbox.call(name, args if isinstance(args, dict) else {})
                    text = json.dumps(tool_out, ensure_ascii=False)
                except Exception as exc:
                    text = json.dumps({"error": str(exc)}, ensure_ascii=False)
                conversation.append(
                    {
                        "type": "function_call_output",
                        "call_id": call.get("call_id"),
                        "output": text,
                    }
                )
            continue

        answer = llm_client.response_answer(result)
        if not answer:
            raise BusinessError(502, "Agent 未返回有效结构化输出")
        try:
            return _parse_json_answer(answer)
        except ValueError as exc:
            raise BusinessError(502, f"Agent 返回的 JSON 无法解析：{exc}") from exc

    raise BusinessError(502, "Agent 工具调用轮次超过上限")


def run_structured_prompt(
    prompt: str,
    *,
    schema_name: str,
    schema: dict[str, Any],
    model_role: str = "main",
    max_output_tokens: int = 8000,
) -> dict[str, Any]:
    prof = config.profile("agent")
    if not prof["api_key"]:
        raise BusinessError(503, "请先配置 Agent API Key")
    model = prof["main_agent_model"] if model_role == "main" else (prof["sub_agent_model"] or prof["main_agent_model"])
    if not model:
        raise BusinessError(503, "请先配置 Agent 模型 ID")
    base = config.provider_base_url(prof["base_url"])
    body = {
        "model": model,
        "input": prompt,
        "tools": [],
        "tool_choice": "none",
        "store": False,
        "max_output_tokens": max_output_tokens,
        "reasoning": {"effort": config.agent_reasoning_effort()},
        "text": {
            "format": {
                "type": "json_schema",
                "name": schema_name,
                "strict": True,
                "schema": schema,
            }
        },
    }
    with usage_context(stage="source_import"):
        res = llm_client.responses_request_with_fallback(base, prof["api_key"], f"Agent {schema_name}", body, timeout=120)
    ans = llm_client.response_answer(res)
    if not ans:
        raise BusinessError(502, "Agent 未返回结构化结果")
    return _parse_json_answer(ans)
