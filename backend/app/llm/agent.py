"""Agent tool-calling runner for site mapping, script authoring, and web discovery."""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable
from typing import Any

from .. import model_settings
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
    "id_path", "image_template", "detail_template", "required_path", "capture_method",
    "kind", "items_path", "image_path", "detail_path", "description_path", "next_path", "total_path",
    "items_css", "image_css", "detail_css", "description_css", "next_css", "terminal_css",
)})
EVIDENCE_GUIDE = """
强制探测与验收规则（不受自定义提示词覆盖）：
- 合格来源优先级：JPEG/PNG 原件、浏览器原始资源、官方 SVG 转 PNG、Playwright 精准元素截图。允许这些方式返回 ready。禁止整页截图或根据文本自行绘图。图片明确的栏目优先，可只规划并提交已核实的部分栏目；未规划栏目留待核查。无需验证全站所有栏目。列表条目有官方图片链接时，脚本只需返回链接，系统负责下载和检查，禁止重复下载或吞掉网络错误。
- required_path 缺值的记录输出 {"event":"skip","reason":"missing_image","stable_id":"记录ID"}，不得将下载失败混作缺图。
- JSON 可用 id_path 提取唯一记录 ID，同源 image_template、detail_template 用 {id} 替换，required_path 只用于判断必要图像数据为空，image_path 不可填写结构文本。输出 stable_id 为原 ID 字符串，image_url 和 page_url 必须匹配模板。无名称时 description 为空。仅需小分页（每页 2~5 条）同时用作验收入口，probe_request.url 与 entry_url 一致。
- 官方外链 SVG 直接输出 image_url，由沙箱自动转高清 PNG，不要使用 local_file。元素采集 extraction.capture_method 取 browser_download（含 Blob 的 img）、inline_svg 或 element_screenshot，items_css 为图表 CSS；脚本 item 同时输出 capture_method、selector=items_css、index（从0）、page_url、image_url=页面地址加 #element-序号、stable_id。系统用 Playwright 重新加载定位并保存该图。其他模式 capture_method 留空。新脚本不得用本地文件代替独立来源。
- 必须引用本任务真实探测结果，可复用本任务上阶段的证据；返回 evidence_ids 引用工具签发的当前任务凭据，不能编造编号。
- 每个栏目返回 structure_key（页面模板+API+分页方式）、evidence_ids（未访问时为空）及 extraction 提取规则。需要POST/API来源时提供 probe_request（url/method/body），普通GET可填写入口URL、GET和空body。
- extraction 的 kind 为 json 或 html。JSON 用点分隔字段路径 items_path/image_path/detail_path/description_path/next_path/total_path，根数组 items_path 填空；HTML 用 items_css/image_css/detail_css/description_css/next_css，可用 terminal_css 指向明确可见的末页/加载结束标记。无关字段填空字符串。
- 必须用带 extraction 的探测核对原图和逐图说明来源。单页结束需要真实来源证据；没有 next_cursor 不代表完成。
- 列表需进入详情取原图时，分别探测列表和详情，用 detail_css/detail_path 建立对应关系。
- HTTP 优先；空壳、延迟加载或交互分页才升级浏览器。浏览器 actions 可连续最多5步 click/scroll/wait。
- 编写时必须实际调用 test_collector_script 试跑最终提交的代码，且至少有一张有效样图。遇到限制返回缺项，不得谎报全站无图片或登录受阻。
- 探测结果的 probes_remaining 是当前阶段还能探测的次数，盘点和编写共享总额度。优先补查缺项，复用已有凭据。
- 盘点阶段只需一个可执行的真实样本即可 ready，不要求全站覆盖或确认所有分页终点。没有可执行样本或编写阶段试跑未通过才返回 status=incomplete，在 notes 列出缺项。仅在实际遇到登录墙、验证码、付费或拒绝访问时返回 manual，evidence_ids 必须引用对应探测凭据。
"""


PREPARATION_STATUS = {"type": "string", "enum": ["ready", "manual", "no_images", "incomplete"]}

SITE_MANIFEST_SCHEMA = object_schema(
    status=PREPARATION_STATUS,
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
    status=PREPARATION_STATUS,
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
        self.sample_found = False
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
                    "description": "Dry-run a candidate Python script defining def collect(ctx): in sandbox and verify JPEG/PNG/SVG or Playwright element captures.",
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

    def _record_terminal_rule(self, url, rules, result):
        # A later probe may generalize a file-specific selector, never drop earlier
        # items or captions. Verification still fetches the source independently.
        facts = result["extracted"]
        if (not rules.get("terminal_css") or not rules.get("next_css") or facts.get("truncated")
                or facts.get("error") or facts.get("next_urls") or not facts.get("terminal")):
            return
        for sc in self.ctx.manifest.get("scopes", []):
            if sc.get("entry_url") != url:
                continue
            original = sc.get("extraction") or {}
            if original.get("kind") != "html" or original.get("capture_method") or rules.get("capture_method"):
                continue
            if (sc.get("probe_request") or {}).get("method", "GET") != "GET":
                continue
            previous = [self.ctx.raw[ref].get("extracted") or {}
                        for ref in sc.get("evidence_ids", []) if ref in self.ctx.raw]
            if not previous or any(f.get("next_urls") for f in previous):
                continue
            def images(data):
                return {(i["image_url"], i.get("description") or "") for i in data.get("items", [])
                        if i.get("image_url")}
            observed = set().union(*(images(data) for data in previous))
            if not observed or not observed.issubset(images(facts)):
                continue
            sc["extraction"] = rules
            sc["evidence_ids"] = [result["evidence_id"]]
            self.ctx.persist()

    def call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        creds_headers = self.credentials.get("headers") if isinstance(self.credentials.get("headers"), dict) else {}
        creds_cookies = str(self.credentials.get("cookies") or "")

        if name in {"probe_http", "probe_browser"}:
            cache_key = hashlib.sha256(json.dumps([name, args], sort_keys=True).encode()).hexdigest()
            if self.ctx and name == "probe_http" and cache_key in self.ctx.probe_cache:
                return {**self.ctx.probe_cache[cache_key], "cached": True, "probes_remaining": 0 if self.sample_found or self.no_progress >= 3 else min(self.allowance - self.probe_calls, self.ctx.remaining_probes(self.stage))}
            if self.sample_found:
                return {"error": "已取得代表样本，立即提交 ready 清单，不再继续探测", "probes_remaining": 0}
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
            facts = result.get("extracted") or {}
            samples = [item for item in facts.get("items", []) if item.get("image_url")]
            # Different paths with the same template do not justify continued mapping.
            from urllib.parse import urlsplit
            signature = json.dumps([
                urlsplit(result.get("final_url") or url).hostname, result.get("json_shape"),
                result.get("content_type"), bool(result.get("links")), bool(result.get("xhr_requests")),
                sorted({urlsplit(i.get("src") or i.get("url") or "").hostname or ""
                        for i in result.get("images", [])}), facts.get("kind"),
                bool(samples), bool(facts.get("next_urls")), bool(facts.get("terminal")),
                any(i.get("description") for i in samples),
                bool(facts.get("items")), bool(result.get("image_info", {}).get("valid")),
            ], sort_keys=True)
            success = 200 <= int(result.get("status") or 0) < 300
            if success and signature not in self.signatures:
                self.signatures.add(signature)
                self.no_progress = 0
                if self.probe_calls >= self.allowance - 3:
                    self.allowance += 4
            else:
                self.no_progress += 1
            if self.stage == "mapping":
                if success and samples and extraction and not preparation._access_barrier(url, result):
                    self.sample_found = True
                    result["guidance"] = "已有可执行图像样本，立即提交 ready，其他入口留给脚本发现。"
                elif self.probe_calls >= 7:
                    result["guidance"] = "立即整理现有证据，仅补查缺失的原图提取规则，禁止逐章访问。"
            if self.ctx:
                result["evidence_id"] = self.ctx.receipt(name, url, result, self.stage)
                if self.sample_found and name == "probe_http" and str(args.get("method") or "GET").upper() == "GET":
                    self.ctx.sample_rules[url] = {
                        "entry_url": url, "scope_key": "sample-" + cache_key[:12],
                        "extraction": extraction, "structure_key": extraction.get("kind", ""),
                        "label": result.get("title") or "代表页面", "evidence_ids": [result["evidence_id"]],
                    }
                    self.ctx.persist()
                if (self.stage == "authoring" and success and samples and facts.get("terminal")
                        and name == "probe_http" and extraction.get("kind") == "html"
                        and str(args.get("method") or "GET").upper() == "GET"):
                    self._record_terminal_rule(url, extraction, result)
                maximum = self.ctx.options["prepare_mapping_probe_limit" if self.stage == "mapping" else "prepare_author_probe_limit"]
                self.allowance = min(self.allowance, maximum)
                result["probes_remaining"] = min(
                    self.ctx.remaining_probes(self.stage), self.allowance - self.probe_calls
                ) if self.no_progress < 3 and not self.sample_found else 0
                if name == "probe_http" and str(args.get("method", "GET")).upper() == "GET" and result.get("status") == 200:
                    self.ctx.probe_cache[cache_key] = result
            return result

        if name == "test_collector_script":
            maximum = self.ctx.options["prepare_trial_limit"] if self.ctx else self.MAX_TESTS
            if (self.ctx.counts["trials"] if self.ctx else self.test_calls) >= maximum:
                return {"error": f"已达到试跑次数上限（{maximum} 次），请返回最终脚本结果"}
            if self.ctx:
                self.ctx.consume("trials")
            self.test_calls += 1
            code = str(args.get("script_code") or "")
            if self.ctx:
                self.ctx.save_candidate(code)
            self._emit(f"正在沙盒试跑候选脚本（第 {self.test_calls}/{maximum} 次）...", "test_collector_script")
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
            if self.ctx:
                from ..db import utcnow
                self.ctx.trial_results.append({"adapter_id": self.ctx.adapter_id, "valid": len(valid_samples),
                    "complete": res.get("completion") == "complete", "at": utcnow().isoformat(),
                    "samples": (res.get("trial_checks") or [])[:5]})
                self.ctx.persist()
            if valid_samples and res.get("completion") == "complete":
                self.last_passing_script = code
                self.tested_hashes.add(hashlib.sha256(code.strip().encode()).hexdigest())
            return {
                "guidance": ("已有真实有效样图，提交通过试跑的完整代码。禁止用诊断脚本代替采集脚本。"
                             if valid_samples else "按具体失败修正，禁止用打印调试信息的脚本消耗试跑次数。"),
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
    ctx = preparation.current()
    if not ctx:
        raise BusinessError(409, "Pi harness 需要受预算管理的准备任务")
    effective_stage = stage or toolbox.stage
    ctx.probe_limit_hit = False
    key = f"{effective_stage}:{schema_name}"
    client = ctx.pi_clients.get(key)
    if client is None:
        client = pi_runner.PiTaskClient(
            preparation_id=ctx.id, stage=effective_stage, toolbox=toolbox,
            model_role=model_role, schema_name=schema_name, schema=schema,
            include_test_script=include_test_script,
            max_turns=max_turns,
        )
        ctx.pi_clients[key] = client
    else:
        client.toolbox = toolbox
    answer = client.run(prompt, progress_cb=progress_cb)
    # Incomplete coverage need not discard the best code that actually ran.
    # It is still subject to the independent verifier and exact hash check below.
    if (include_test_script and answer.get("status") == "incomplete" and toolbox.last_passing_script
            and ctx.manifest.get("evidence_ids")):
        if answer.get("script_code") and answer["script_code"].strip() != toolbox.last_passing_script.strip():
            try:
                ctx.save_candidate(answer["script_code"])
            except BusinessError as exc:
                if exc.status_code != 422:
                    raise
        answer = {"status": "ready", "script_code": toolbox.last_passing_script,
                  "strategy_summary": "使用本轮已试跑候选，剩余覆盖待核查",
                  "evidence_ids": ctx.manifest["evidence_ids"]}
    if schema_name not in {"site_manifest", "script_author"} or answer.get("status") != "ready":
        return answer
    # Bind references only to successful receipts from this preparation. Never trust
    # generated UUIDs or promote untested code based on the model's assertion.
    good = {r["id"]: r for r in ctx.receipts if 200 <= int(r["status"] or 0) < 400}
    def bind(record, url):
        refs = [r for r in record.get("evidence_ids", []) if r in good]
        if not refs:
            refs = [rid for rid, r in good.items() if url in (r["url"], r.get("final_url"))]
        record["evidence_ids"] = refs

    bind(answer, toolbox.entry_url)
    for scope in answer.get("scopes", []):
        bind(scope, scope.get("entry_url"))
    if include_test_script:
        code = str(answer.get("script_code") or "").strip()
        digest = hashlib.sha256(code.encode()).hexdigest()
        if code and toolbox.tested_hashes and digest not in toolbox.tested_hashes and ctx.counts["trials"] < ctx.options["prepare_trial_limit"]:
            first = next(iter(ctx.manifest.get("scopes") or []), {})
            toolbox.call("test_collector_script", {"entry_url": first.get("entry_url", toolbox.entry_url),
                         "scope_key": first.get("scope_key", "default"), "max_pages": 1, "script_code": code})
        if not code or digest not in toolbox.tested_hashes:
            if code:
                ctx.save_candidate(code)
            raise BusinessError(422, "最终代码未完成有效试跑，请用候选脚本续编")
    ctx.validate_refs(answer.get("evidence_ids") or [])
    return answer


def run_structured_prompt(
    prompt: str,
    *,
    schema_name: str,
    schema: dict[str, Any],
    model_role: str = "main",
    max_output_tokens: int = 8000,
) -> dict[str, Any]:
    role = "main" if model_role == "main" else "sub"
    target = model_settings.resolve(role)
    conn = target.require_connection(role)
    body = {
        "model": target.upstream_id,
        "input": prompt,
        "tools": [],
        "tool_choice": "none",
        "store": False,
        "max_output_tokens": max_output_tokens,
        "reasoning": {"effort": target.reasoning_effort},
        "text": {
            "format": {
                "type": "json_schema",
                "name": schema_name,
                "strict": True,
                "schema": schema,
            }
        },
    }
    with usage_context(stage="source_import", connection=conn):
        res = llm_client.responses_request_with_fallback(conn.base_url, conn.api_key, f"Agent {schema_name}", body, timeout=120)
    ans = llm_client.response_answer(res)
    if not ans:
        raise BusinessError(502, "Agent 未返回结构化结果")
    return _parse_json_answer(ans)
