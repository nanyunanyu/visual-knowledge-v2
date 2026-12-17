"""Shared bounded preparation session and durable, compact probe receipts."""

from __future__ import annotations

import hashlib
import json
import re
import time
from contextvars import ContextVar
from functools import wraps
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import uuid4

from sqlalchemy import func, select

from .. import config, jobs
from ..db import db_session, utcnow
from ..db.models import ModelCallLog, PreparationReport, Site, SiteAdapter
from ..errors import BusinessError, PreparationIncomplete, SiteAccessBlocked

POLICY_VERSION = 3
_current: ContextVar[Preparation | None] = ContextVar("preparation", default=None)


def _access_barrier(url: str, result: dict[str, Any]) -> str:
    status = result.get("status")
    if status in (401, 402, 403):
        return f"HTTP {status}"
    if status != 200:
        return ""
    # A link to a login page in a public page's navigation is not a gate.
    final_path = urlsplit(result.get("final_url") or url).path.rstrip("/")
    if final_path != urlsplit(url).path.rstrip("/") and re.search(
        r"/(login|sign[-_]?in|captcha|paywall)$", final_path, re.I
    ):
        return "跳转至访问验证页"
    if re.search(
        r"^(?:log[ -]?in\b|sign[ -]?in\b|access denied\b|captcha\b|verify you are human\b|"
        r"subscription required\b|请先登录|登录验证|验证码|访问被拒绝|人机验证|需要订阅)",
        str(result.get("title") or "").strip(),
        re.I,
    ):
        return "访问验证页标题"
    return ""


def safe_url(value: str) -> str:
    try:
        p = urlsplit(value)
        sensitive = re.compile(
            r"token|key|auth|cookie|signature|credential|password|secret|session|verifier|^sig$|^expires$", re.I
        )
        query = urlencode([(k, "[redacted]" if sensitive.search(k) else v) for k, v in parse_qsl(p.query)])
        host = p.netloc.rsplit("@", 1)[-1]
        return urlunsplit((p.scheme, host, p.path, query, ""))[:2000]
    except ValueError:
        return "[invalid URL]"


def compact(value: Any, key: str = "", *, complete=False) -> Any:
    # Load saved secrets once per document, not once per field or scope.
    return _compact(value, key, complete, config.redaction_keys())


def _compact(value, key, complete, secrets):
    if re.search(
        r"^(headers|request_headers|cookies|body|html_digest|json_preview|artifact_b64|script_code|post_data|body_preview|embedded_scripts)$",
        key,
        re.I,
    ):
        return "[omitted]"
    if isinstance(value, dict):
        return {
            str(k): _compact(v, str(k), complete, secrets)
            for k, v in list(value.items())[: None if complete else 60]
        }
    if isinstance(value, list):
        return [_compact(v, key, complete, secrets) for v in value[: None if complete else 200]]
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, "[REDACTED]")
        if value.startswith(("https://", "http://")):
            return safe_url(value)
        value = re.sub(r"https?://[^\s\"<>]+", lambda m: safe_url(m.group()), value)
        return value if complete else value[:1000]
    return value


class Preparation:
    def __init__(self, site_id: str):
        self.site_id = site_id
        self.id = str(uuid4())
        self.options = config.collector_options()
        self.started = time.monotonic()
        self.deadline = self.started + self.options["prepare_timeout_minutes"] * 60
        self.receipts: list[dict[str, Any]] = []
        self.raw: dict[str, dict[str, Any]] = {}
        self.counts = {"probes": 0, "turns": 0, "trials": 0, "repairs": 0}
        self.stage_probes: dict[str, int] = {}
        self.probe_limit_hit = False
        self.manifest: dict[str, Any] = {}
        self.verification: dict[str, Any] = {}
        self.adapter_id: str | None = None
        self.status = "running"
        self.reason = ""
        self._phase = "prepare"
        self.probe_cache: dict[str, dict] = {}
        self.candidates: dict[str, str] = {}
        self.trial_results: list[dict] = []
        self.first_trial = {}
        self.elapsed_by_phase = {}
        self.phase_started = self.started
        self.batch = 0
        self.collect_requested = False
        self.pending_scopes = []
        self.sample_rules = {}
        self.resume_report_id = ""
        self.resume_hint: dict[str, Any] = {}
        self.pi_clients: dict[str, Any] = {}
        attempt = jobs.repository.current_attempt.get()
        self.job_id = attempt[0] if attempt else ""
        with db_session() as db:
            site = db.get(Site, site_id)
            if not site or site.deleted_at is not None:
                raise BusinessError(404, "站点不存在")
            self.entry_url = site.entry_url
            self.initial_active_adapter_id = site.active_adapter_id
            db.add(PreparationReport(id=self.id, site_id=site_id, job_id=self.job_id, data={}))
        self.persist()

    @property
    def phase(self):
        return self._phase

    @phase.setter
    def phase(self, value):
        now = time.monotonic()
        self.elapsed_by_phase[self._phase] = self.elapsed_by_phase.get(self._phase, 0) + now - self.phase_started
        self.phase_started, self._phase = now, value

    def save_candidate(self, code: str):
        from ..sites.adapters import save_adapter_version

        digest = hashlib.sha256(code.strip().encode()).hexdigest()
        if digest not in self.candidates:
            with db_session() as db:
                previous = db.scalar(
                    select(SiteAdapter)
                    .where(
                        SiteAdapter.site_id == self.site_id,
                        SiteAdapter.script_sha256 == digest,
                        SiteAdapter.origin == "agent_generated",
                        SiteAdapter.verification_status == "draft",
                        SiteAdapter.enabled.is_(True),
                        SiteAdapter.manifest_json == self.manifest,
                        SiteAdapter.id != (self.initial_active_adapter_id or ""),
                    )
                    .order_by(SiteAdapter.version.desc())
                    .limit(1)
                )
                if previous:
                    self.candidates[digest] = previous.id
        if digest not in self.candidates:
            row = save_adapter_version(
                self.site_id,
                script_code=code.strip(),
                origin="agent_generated",
                strategy_summary="AI 试跑候选",
                manifest=self.manifest,
            )
            self.candidates[digest] = row["id"]
        self.adapter_id = self.candidates[digest]
        self.persist()
        return self.adapter_id

    def resume(self, report_id="", *, automatic=False):
        with db_session() as db:
            query = (
                select(PreparationReport)
                .where(
                    PreparationReport.site_id == self.site_id,
                    PreparationReport.status != "running",
                    PreparationReport.id != self.id,
                )
                .order_by(PreparationReport.created_at.desc())
            )
            if report_id:
                query = query.where(PreparationReport.id == report_id)
            best_rank = -1
            for report in db.scalars(query.execution_options(yield_per=10)):
                previous = report.data
                if previous.get("entry_url") != safe_url(self.entry_url):
                    continue
                snap = report.resume_snapshot or {}
                passed = next(
                    (
                        t.get("adapter_id")
                        for t in reversed(previous.get("trial_results", []))
                        if t.get("valid") and t.get("complete")
                    ),
                    None,
                )
                candidate = report.adapter_id if report.adapter_id == self.initial_active_adapter_id and report.adapter_id else passed or report.adapter_id
                ad = db.get(SiteAdapter, candidate) if candidate else None
                if ad and (ad.site_id != self.site_id or not ad.enabled or ad.origin != "agent_generated"):
                    ad = None
                manifest = snap.get("manifest") or previous.get("manifest") or {}
                if not manifest.get("scopes") and snap.get("samples"):
                    manifest = {**manifest, "scopes": snap["samples"]}
                rank = (2 if passed or ad.verification_status in ("verified", "partial") else 1) if ad else 0
                if automatic and not ad and not manifest.get("scopes"):
                    continue
                if rank <= best_rank:
                    continue
                best_rank = rank
                self.resume_hint = {
                    "manifest": manifest,
                    "missing": previous.get("stop_reason"),
                    "verification": previous.get("verification", {}).get("issues", []),
                    "code": ad.script_code if ad else "",
                    "adapter_id": ad.id if ad else None,
                }
                self.pending_scopes = snap.get("pending_scopes") or []
                self.resume_report_id = report.id
                if rank == 2:
                    break
            if not self.resume_report_id and not automatic:
                raise BusinessError(409, "报告不存在、任务尚未结束或站点入口不匹配")
        self.persist()

    def remaining(self, *, preparing: bool = False) -> float:
        reserve = (
            self.options["prepare_timeout_minutes"] * 60 * (0.65 if self.phase == "mapping" else 0.4)
            if preparing
            else 0
        )
        return max(0.0, self.deadline - time.monotonic() - reserve)

    def check(self, *, preparing: bool = False) -> None:
        with db_session() as db:
            jobs.verify_lease(db)
        if self.remaining(preparing=preparing) < 1:
            raise BusinessError(408, "准备任务已达到时间预算，已保留证据、候选和报告")

    def _probe_reserve(self) -> int:
        if self.phase in {"prepare", "mapping", "authoring", "repair"}:
            return min(24, max(2, self.options["prepare_probe_limit"] // 5))
        return 0

    def remaining_probes(self, stage: str) -> int:
        remaining = self.options["prepare_probe_limit"] - self._probe_reserve() - self.counts["probes"]
        if stage == "mapping":
            remaining -= min(16, self.options["prepare_probe_limit"] * 2 // 15)
        if stage in {"mapping", "authoring"}:
            key = "prepare_mapping_probe_limit" if stage == "mapping" else "prepare_author_probe_limit"
            remaining = min(remaining, self.options[key] - self.stage_probes.get(stage, 0))
        return max(0, remaining)

    def probe_limit_message(self, stage: str) -> str:
        limit = self.options["prepare_probe_limit"]
        reserve = self._probe_reserve()
        used = self.counts["probes"]
        if stage == "mapping" and used < limit - reserve and not self.remaining_probes("mapping"):
            writing = min(16, limit * 2 // 15)
            if used >= limit - reserve - writing:
                return f"盘点探测预算已耗尽（已用 {used} 次，编写预留 {writing} 次，验收预留 {reserve} 次）"
        if used >= limit - reserve:
            return f"探测预算已耗尽（已用 {used} 次，总计 {limit} 次，验收预留 {reserve} 次）"
        label = "盘点" if stage == "mapping" else "编写"
        return f"{label}探测预算已耗尽（已用 {self.stage_probes.get(stage, 0)} 次）"

    def consume(self, kind: str, *, stage: str = "") -> None:
        self.check(
            preparing=kind in {"probes", "turns", "trials"} and self.phase in {"prepare", "mapping", "authoring"}
        )
        if kind == "probes":
            if not self.remaining_probes(stage):
                self.probe_limit_hit = True
                raise PreparationIncomplete(self.probe_limit_message(stage))
            if stage in {"mapping", "authoring"}:
                self.stage_probes[stage] = self.stage_probes.get(stage, 0) + 1
        else:
            limit_key = {
                "turns": "prepare_turn_limit",
                "trials": "prepare_trial_limit",
                "repairs": "prepare_max_repairs",
            }[kind]
            if self.counts[kind] >= self.options[limit_key]:
                raise BusinessError(422, f"{kind} 预算已耗尽")
        if kind == "trials" and not self.first_trial:
            self.first_trial = {
                "seconds": round(time.monotonic() - self.started, 1),
                "probes": self.counts["probes"],
            }
        self.counts[kind] += 1
        self.persist()

    def check_agent_result(self, result: dict[str, Any], stage: str) -> None:
        status = result.get("status")
        if status in ("ready", "no_images"):
            return
        # Only current-task probe responses can corroborate an access barrier.
        if status == "manual" and not self.probe_limit_hit:
            refs = result.get("evidence_ids")
            valid_refs = isinstance(refs, list) and all(isinstance(ref, str) and ref in self.raw for ref in refs)
            if valid_refs and any(
                r["stage"] == stage and r.get("access_barrier") and r["id"] in refs for r in self.receipts
            ):
                return
        label = "站点盘点" if stage == "mapping" else "脚本编写"
        reasons = []
        if not self.remaining_probes(stage):
            reasons.append(self.probe_limit_message(stage))
        elif status == "manual":
            reasons.append("缺少可核实的访问限制凭据")
        if result.get("notes"):
            reasons.append(str(result["notes"]).strip())
        detail = compact("。".join(reasons)) or "缺少完整的探测或验证结果"
        raise PreparationIncomplete(f"{label}未完成。{detail}")

    def receipt(self, kind: str, url: str, result: dict[str, Any], stage: str) -> str:
        self.check()
        rid = str(uuid4())
        facts = result.get("extracted") or {}
        structure = json.dumps(
            {
                "shape": result.get("json_shape"),
                "type": result.get("content_type"),
                "controls": [c.get("tag") for c in result.get("controls", []) if isinstance(c, dict)],
                "source": facts.get("kind"),
            },
            sort_keys=True,
        )
        record = {
            "id": rid,
            "kind": kind,
            "stage": stage,
            "url": url,
            "final_url": result.get("final_url", url),
            "status": result.get("status", 0),
            "structure": hashlib.sha256(structure.encode()).hexdigest()[:16],
            "image_count": len(result.get("images", [])),
            "link_count": len(result.get("links", [])),
            "facts": facts,
            "error": result.get("error", ""),
        }
        if stage in {"mapping", "authoring"} and urlsplit(url).hostname == urlsplit(self.entry_url).hostname:
            barrier = _access_barrier(url, result)
            if barrier:
                record["access_barrier"] = barrier
        self.receipts.append(record)
        self.raw[rid] = result
        self.persist()
        return rid

    def validate_refs(self, refs: list[str], *, successful: bool = True) -> list[dict[str, Any]]:
        found = {r["id"]: r for r in self.receipts}
        if not refs or any(r not in found for r in refs):
            raise BusinessError(422, "缺少当前任务的真实探测证据编号")
        records = [found[r] for r in refs]
        if successful and not any(200 <= int(r["status"] or 0) < 400 for r in records):
            raise BusinessError(422, "探测尚未取得成功响应")
        return records

    def persist(self) -> None:
        elapsed = self.elapsed_by_phase.copy()
        elapsed[self.phase] = elapsed.get(self.phase, 0) + time.monotonic() - self.phase_started
        data = {
            "schema_version": 3,
            "batch": self.batch,
            "first_trial": self.first_trial,
            "phase_seconds": {k: round(v, 1) for k, v in elapsed.items()},
            "reused_scopes": len(self.resume_hint.get("manifest", {}).get("scopes", [])),
            "policy_version": POLICY_VERSION,
            "entry_url": self.entry_url,
            "config": self.options,
            "elapsed_seconds": round(time.monotonic() - self.started, 1),
            "budget": self.counts,
            "phase": self.phase,
            "trial_results": self.trial_results,
            "resume_report_id": self.resume_report_id,
            "stage_probes": self.stage_probes,
            "stop_reason": self.reason,
            "receipts": self.receipts,
            "manifest": self.manifest,
            "verification": self.verification,
        }
        data = compact(data)
        # Bound report growth without discarding activation-critical verification fields.
        while len(json.dumps(data, ensure_ascii=False).encode()) > 250_000:
            largest = max(
                (r for r in data.get("receipts", []) if r.get("facts") and not r["facts"].get("summary_omitted")),
                key=lambda r: len(json.dumps(r.get("facts", {}))),
                default=None,
            )
            if largest and largest.get("facts"):
                largest["facts"] = {"summary_omitted": True}
            elif data.get("manifest", {}).get("scopes"):
                data["manifest"]["scopes"] = data["manifest"]["scopes"][: len(data["manifest"]["scopes"]) // 2]
            else:
                # Retain verdicts and issues when sample details dominate the report.
                verification = data.get("verification") or {}
                verification.pop("sample_checks", None)
                verification.pop("description_stats", None)
                for row in verification.get("scope_results", []):
                    row.pop("sample_checks", None)
                    row.pop("description_stats", None)
                break
        with db_session() as db:
            row = db.get(PreparationReport, self.id)
            if row:
                if self.job_id:
                    stats = db.execute(
                        select(
                            ModelCallLog.stage,
                            func.count(),
                            func.sum(ModelCallLog.input_tokens),
                            func.sum(ModelCallLog.cache_read_tokens),
                            func.sum(ModelCallLog.output_tokens),
                        )
                        .where(ModelCallLog.job_id == self.job_id)
                        .group_by(ModelCallLog.stage)
                    )
                    data["stage_usage"] = {
                        stage: dict(calls=n, input=i, cached=c, output=o) for stage, n, i, c, o in stats
                    }
                row.resume_snapshot = compact(
                    {
                        "manifest": self.manifest,
                        "pending_scopes": self.pending_scopes,
                        "samples": list(self.sample_rules.values()),
                    },
                    complete=True,
                )
                row.data = data
                row.adapter_id = self.adapter_id
                row.status = self.status
                row.updated_at = utcnow()


def current() -> Preparation | None:
    return _current.get()


def bounded_timeout(seconds: float, *, preparing: bool | None = None) -> float:
    ctx = current()
    if ctx:
        if preparing is None:
            preparing = ctx.phase in {"prepare", "mapping", "authoring"}
        ctx.check(preparing=preparing)
        return max(0.1, min(seconds, ctx.remaining(preparing=preparing) - 0.1))
    return seconds


def prepared(fn):
    @wraps(fn)
    def wrapper(site_id: str, *args, **kwargs):
        if current():
            if current().site_id != site_id:
                raise BusinessError(409, "准备任务不能跨站点复用证据")
            return fn(site_id, *args, **kwargs)
        ctx = Preparation(site_id)
        token = _current.set(ctx)
        try:
            result = fn(site_id, *args, **kwargs)
            ctx.status = (
                "passed"
                if result.get("verification_status") == "verified"
                else (
                    "candidate"
                    if result.get("adapter_id") or result.get("scope_results")
                    else ("blocked" if result.get("status") == "blocked" else "mapped")
                )
            )
            ctx.reason = result.get("stop_reason", "")
            if ctx.remaining() < 1:
                ctx.status = "timeout"
                ctx.reason = "达到任务时间预算，候选与证据已保留"
            result["preparation_report_id"] = ctx.id
            return result
        except BaseException as exc:
            job = jobs.get(ctx.job_id) if ctx.job_id else None
            ctx.reason = str(getattr(exc, "detail", exc))[:1000]
            if job and job["status"] == "cancelled":
                ctx.status, ctx.reason = "cancelled", "任务已取消，候选与探测证据已保留"
            elif isinstance(exc, jobs.LeaseLost):
                ctx.status, ctx.reason = "interrupted", "任务租约已失效，禁止激活"
            elif isinstance(exc, SiteAccessBlocked):
                ctx.status = "blocked"
            elif ctx.status != "blocked":
                ctx.status = "timeout" if getattr(exc, "status_code", 0) == 408 else "failed"
            raise
        finally:
            try:
                for client in ctx.pi_clients.values():
                    try:
                        client.close()
                    except Exception:
                        pass
                ctx.pi_clients.clear()
                ctx.persist()
            finally:
                _current.reset(token)

    return wrapper


def list_reports(site_id: str) -> dict[str, Any]:
    with db_session() as db:
        rows = db.scalars(
            select(PreparationReport)
            .where(PreparationReport.site_id == site_id)
            .order_by(PreparationReport.created_at.desc())
            .limit(20)
        ).all()
        return {
            "items": [
                {
                    "id": r.id,
                    "job_id": r.job_id,
                    "adapter_id": r.adapter_id,
                    "status": r.status,
                    "created_at": r.created_at.isoformat(),
                    "updated_at": r.updated_at.isoformat(),
                    "elapsed_seconds": r.data.get("elapsed_seconds", 0),
                    "stop_reason": r.data.get("stop_reason", ""),
                }
                for r in rows
            ]
        }


def get_report(site_id: str, report_id: str) -> dict[str, Any]:
    with db_session() as db:
        r = db.get(PreparationReport, report_id)
        if not r or r.site_id != site_id:
            raise BusinessError(404, "准备报告不存在")
        usage = (
            db.execute(
                select(
                    func.sum(ModelCallLog.input_tokens),
                    func.sum(ModelCallLog.output_tokens),
                    func.sum(ModelCallLog.cost),
                    func.count().filter(ModelCallLog.usage_known.is_(False)),
                ).where(
                    ModelCallLog.job_id == r.job_id,
                    (ModelCallLog.site_id == site_id)
                    | (ModelCallLog.site_id == "")
                    | ModelCallLog.site_id.is_(None),
                    ModelCallLog.started_at >= r.created_at,
                )
            ).one()
            if r.job_id
            else (None, None, None, None)
        )
        return {
            "id": r.id,
            "status": r.status,
            "adapter_id": r.adapter_id,
            "job_id": r.job_id,
            **r.data,
            "usage": {
                "input_tokens": usage[0],
                "output_tokens": usage[1],
                "cost": str(usage[2]) if usage[2] is not None else None,
                "unknown_calls": usage[3],
            },
        }
