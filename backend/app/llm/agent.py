"""Agent tool-calling runner for site mapping, script authoring, and web discovery."""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable
from typing import Any

from .. import config, jobs
from ..collection import sandbox_client, preparation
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


EXTRACTION_SCHEMA = object_schema(**{k: {"type": "string"} for k in (
    "kind", "items_path", "image_path", "detail_path", "description_path", "next_path", "total_path",
    "items_css", "image_css", "detail_css", "description_css", "next_css", "terminal_css",
)})
EVIDENCE_GUIDE = """
强制探测与验收规则（不受自定义提示词覆盖）：
- 必须真实调用探测工具；返回 evidence_ids 引用工具签发的当前任务凭据，不能编造编号。
- 每个栏目返回 structure_key（页面模板+API+分页方式）、evidence_ids（未访问时为空）及 extraction 提取规则。需要POST/API来源时提供 probe_request（url/method/body），普通GET可填写入口URL、GET和空body。
- extraction 的 kind 为 json 或 html。JSON 用点分隔字段路径 items_path/image_path/detail_path/description_path/next_path/total_path，根数组 items_path 填空；HTML 用 items_css/image_css/detail_css/description_css/next_css，可用 terminal_css 指向明确可见的末页/加载结束标记。无关字段填空字符串。
- 必须用带 extraction 的探测核对原图和逐图说明来源。单页结束需要真实来源证据；没有 next_cursor 不代表完成。
- 列表需进入详情取原图时，分别探测列表和详情，用 detail_css/detail_path 建立对应关系。
- HTTP 优先；空壳、延迟加载或交互分页才升级浏览器。浏览器 actions 可连续最多5步 click/scroll/wait。
- 编写时必须实际调用 test_collector_script 试跑最终提交的代码，且至少有一张有效样图。遇到限制返回缺项，不得谎报全站无图片或登录受阻。
"""


SITE_MANIFEST_SCHEMA = object_schema(
    status={"type": "string", "enum": ["ready", "manual", "no_images"]},
    evidence_ids={"type": "array", "items": {"type": "string"}},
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
            structure_key={"type": "string"},
            evidence_ids={"type": "array", "items": {"type": "string"}},
            extraction=EXTRACTION_SCHEMA,
            probe_request=object_schema(url={"type": "string"}, method={"type": "string", "enum": ["GET", "POST"]}, body={"type": "string"}),
        ),
    },
    notes={"type": "string"},
)

SCRIPT_AUTHOR_SCHEMA = object_schema(
    evidence_ids={"type": "array", "items": {"type": "string"}},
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
        self.ctx = preparation.current()
        self.allowance = 12 if stage == "mapping" else 8
        self.no_progress = 0
        self.signatures: set[str] = set()
        self.tested_hashes: set[str] = set()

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
                        "extraction": EXTRACTION_SCHEMA,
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
                        "extraction": EXTRACTION_SCHEMA,
                        "wait_ms": {"type": "integer", "default": 2000},
                        "scroll_steps": {"type": "integer", "default": 1},
                        "click_selector": {"type": "string"},
                        "actions": {"type": "array", "maxItems": 5, "items": {"type": "object", "properties": {"type": {"type": "string", "enum": ["click", "scroll", "wait"]}, "selector": {"type": "string"}, "wait_ms": {"type": "integer"}}}},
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
                            "scope_key": {"type": "string"},
                            "script_code": {"type": "string"},
                            "entry_url": {"type": "string"},
                            "cursor": {"type": "string", "default": ""},
                            "max_pages": {"type": "integer", "default": 2},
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

        if name in {"probe_http", "probe_browser"}:
            if self.probe_calls >= (self.allowance if self.ctx else self.MAX_PROBES) or self.no_progress >= 3:
                return {"error": "探测额度已耗尽或连续3次没有新发现，请提交已有证据与缺项"}
            if self.ctx:
                self.ctx.consume("probes", stage=self.stage)
            self.probe_calls += 1
            url = str(args.get("url") or self.entry_url)
            self.visited_urls.append(url)
            self._emit(f"正在探测结构（{self.probe_calls}/{self.allowance}）：{url[:80]}", name)
            extraction = args.get("extraction") or {}
            if name == "probe_http":
                result = sandbox_client.probe_http(url, method=str(args.get("method") or "GET"), headers={**creds_headers, **(args.get("headers") or {})}, body=args.get("body"), cookies=creds_cookies, extraction=extraction)
            else:
                result = sandbox_client.probe_browser(url, wait_ms=int(args.get("wait_ms") or 2000), scroll_steps=int(args.get("scroll_steps") or 1), click_selector=str(args.get("click_selector") or ""), actions=args.get("actions") or [], extraction=extraction, headers=creds_headers, cookies=creds_cookies)
            # URLs and structural/API facts count as discoveries; repeated identical probes do not.
            facts = result.get("extracted") or {}
            signature = json.dumps({"url": result.get("final_url", url), "shape": result.get("json_shape"), "links": [x.get("url") for x in result.get("links", [])], "xhr": [x.get("url") for x in result.get("xhr_requests", [])], "facts": facts}, sort_keys=True)
            if signature not in self.signatures and 200 <= int(result.get("status") or 0) < 400:
                self.signatures.add(signature)
                self.no_progress = 0
                self.allowance += 4
            else:
                self.no_progress += 1
            if self.ctx:
                result["evidence_id"] = self.ctx.receipt(name, url, result, self.stage)
                maximum = self.ctx.options["prepare_mapping_probe_limit" if self.stage == "mapping" else "prepare_author_probe_limit"]
                self.allowance = min(self.allowance, maximum)
            return result

        if name == "test_collector_script":
            if self.test_calls >= (self.ctx.options["prepare_trial_limit"] if self.ctx else self.MAX_TESTS):
                return {"error": f"已达到试跑次数上限（{self.MAX_TESTS} 次），请返回最终脚本结果"}
            if self.ctx:
                self.ctx.consume("trials")
            self.test_calls += 1
            code = str(args.get("script_code") or "")
            self._emit(f"正在沙盒试跑候选脚本（第 {self.test_calls}/{self.MAX_TESTS} 次）...", "test_collector_script")
            res = sandbox_client.run_script(
                code,
                entry_url=str(args.get("entry_url") or self.entry_url),
                scope_key=str(args.get("scope_key") or "default"),
                cursor=str(args.get("cursor") or ""),
                max_pages=min(max(1, int(args.get("max_pages") or 2)), 4),
                max_items=0,
                hard_item_limit=1000,
                mode="trial",
                headers=creds_headers,
                cookies=creds_cookies,
                timeout_seconds=60,
                verify_trial_samples=True,
            )
            valid_samples = [c for c in res.get("trial_checks") or [] if c.get("valid")]
            if valid_samples and res.get("completion") == "complete":
                self.last_passing_script = code
                self.tested_hashes.add(hashlib.sha256(code.encode()).hexdigest())
            return {
                "ok": res.get("ok"),
                "completion": res.get("completion"),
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


def _bind_current_stage_evidence(answer: dict[str, Any], toolbox: ProbeToolbox) -> dict[str, Any]:
    """Replace model-echoed evidence IDs with receipts issued for this stage.

    Models occasionally omit or mistype UUIDs they just received from tools.
    The backend owns these receipts, so it can safely repair that reference
    while still requiring a real successful probe before accepting a ready
    result. Scope references are kept only when they match this stage and are
    otherwise filled from an exact URL match.
    """
    ctx = toolbox.ctx
    if not ctx:
        return answer

    receipts = [receipt for receipt in ctx.receipts if receipt.get("stage") == toolbox.stage]
    by_id = {receipt["id"]: receipt for receipt in receipts}
    status = answer.get("status")
    claimed = answer.get("evidence_ids")
    claimed = claimed if isinstance(claimed, list) else []
    refs = list(dict.fromkeys(ref for ref in claimed if isinstance(ref, str) and ref in by_id))
    if status == "ready":
        refs = [ref for ref in refs if 200 <= int(by_id[ref].get("status") or 0) < 400]
    if not refs:
        refs = [
            receipt["id"]
            for receipt in receipts
            if status != "ready" or 200 <= int(receipt.get("status") or 0) < 400
        ]
    answer["evidence_ids"] = refs

    for scope in answer.get("scopes") or []:
        if not isinstance(scope, dict):
            continue
        scope_claimed = scope.get("evidence_ids")
        scope_refs = list(
            dict.fromkeys(
                ref for ref in scope_claimed or []
                if isinstance(ref, str) and ref in by_id
            )
        )
        if not scope_refs:
            entry_url = scope.get("entry_url")
            scope_refs = [
                receipt["id"] for receipt in receipts
                if entry_url and receipt.get("url") == entry_url
            ]
        scope["evidence_ids"] = scope_refs
    return answer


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
    from . import pi_runner
    if pi_runner.enabled():
        ctx = preparation.current()
        if not ctx:
            raise BusinessError(409, "Pi harness 需要受预算管理的准备任务")
        effective_stage = stage or toolbox.stage
        key = f"{effective_stage}:{schema_name}"
        client = ctx.pi_clients.get(key)
        if client is None:
            client = pi_runner.PiTaskClient(
                preparation_id=ctx.id, stage=effective_stage, toolbox=toolbox,
                model_role=model_role, schema_name=schema_name, schema=schema,
                max_turns=max_turns,
            )
            ctx.pi_clients[key] = client
        else:
            client.toolbox = toolbox
        return client.run(prompt, progress_cb=progress_cb)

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
    conversation: list[dict[str, Any]] = [{"role": "user", "content": prompt + "\n\n" + EVIDENCE_GUIDE}]
    cb = progress_cb or toolbox.progress_cb
    effective_stage = stage or toolbox.stage
    action_label = "AI 脚本编写" if include_test_script else "AI 结构盘点"

    for turn in range(1, max_turns + 1):
        if toolbox.ctx:
            toolbox.ctx.consume("turns")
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
            result = llm_client.responses_request_with_fallback(base, prof["api_key"], f"Agent {schema_name}", body, timeout=preparation.bounded_timeout(180, preparing=bool(toolbox.ctx and toolbox.ctx.phase != "repair")))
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
                except jobs.LeaseLost:
                    raise
                except Exception as exc:
                    if isinstance(exc, BusinessError) and exc.status_code == 408:
                        raise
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
            parsed = _parse_json_answer(answer)
            if toolbox.ctx:
                try:
                    parsed = _bind_current_stage_evidence(parsed, toolbox)
                    refs = parsed.get("evidence_ids") or []
                    records = toolbox.ctx.validate_refs(refs, successful=parsed.get("status") == "ready")
                    if parsed.get("status") == "manual" and any(int(r.get("status") or 0) in {401, 403} for r in records):
                        toolbox.ctx.status = "blocked"
                        return parsed
                    if parsed.get("status") == "ready":
                        if not include_test_script and not parsed.get("scopes"):
                            raise BusinessError(422, "盘点缺少有效栏目清单")
                        if not toolbox.probe_calls:
                            raise BusinessError(422, "本阶段尚未实际探测网页")
                        if include_test_script and hashlib.sha256(str(parsed.get("script_code") or "").encode()).hexdigest() not in toolbox.tested_hashes:
                            raise BusinessError(422, "最终代码尚未完成有效样图试跑，请试跑最终代码")
                    else:
                        # Do not accept an AI label alone as proof of a gate or no-image site.
                        raise BusinessError(422, "受阻或无图片结论需人工核对，已保存探测报告")
                except BusinessError as exc:
                    conversation.extend(output)
                    conversation.append({"role": "user", "content": f"后端检查未通过：{exc.detail}。请使用工具补齐证据。"})
                    continue
            return parsed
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
