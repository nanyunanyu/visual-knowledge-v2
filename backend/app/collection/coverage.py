"""Expand a verified candidate without granting permissions to untested scopes."""

from __future__ import annotations

import hashlib
import re

from sqlalchemy import select

from .. import config, jobs
from ..db import db_session
from ..db.models import Job, Site, SiteAdapter, SiteScope
from ..errors import BusinessError
from ..sites import url_utils
from . import sandbox_client, verifier


def requested(ctx):
    if ctx.job_id and not ctx.collect_requested:
        with db_session() as db:
            jobs.verify_lease(db)
            ctx.collect_requested = bool((db.get(Job, ctx.job_id).payload or {}).get("collect_after"))
    return ctx.collect_requested


def resume_active(ctx):
    """Only reuse the active version's own, still applicable, independent verdicts."""
    if not ctx.initial_active_adapter_id or ctx.resume_hint.get("adapter_id") != ctx.initial_active_adapter_id:
        return None
    with db_session() as db:
        ad = db.get(SiteAdapter, ctx.initial_active_adapter_id)
        site = db.get(Site, ctx.site_id)
        if not ad or ad.verification_status != "partial" or not ad.verified_scopes:
            return None
        try:
            verifier.require_activation(db, site, ad)
        except BusinessError:
            return None
        report = ad.verification_report_json
        if not all(row.get("fingerprint") for row in report["scope_results"]):
            return None
        ctx.adapter_id = ad.id
        ctx.manifest = ad.manifest_json
        ctx.verification = report
        return {
            "adapter_id": ad.id,
            "activated": True,
            "version": ad.version,
            "report": report,
            "verification_status": "partial",
            "stop_reason": "部分栏目已通过，其余待核查",
        }


def _expand_manifest(ctx, code):
    samples = ctx.manifest.get("scopes") or []
    if not samples:
        return ctx.manifest
    known = {s["scope_key"]: s for s in samples}
    with db_session() as db:
        existing = db.scalars(select(SiteScope).where(SiteScope.site_id == ctx.site_id)).all()
    urls = {s["entry_url"] for s in samples}
    reserved = {s.scope_key: s.entry_url for s in existing}
    skipped = {s.entry_url for s in existing if s.status == "skipped"}
    sources = list(ctx.pending_scopes)
    sources.extend(
        {"scope_key": s.scope_key, "entry_url": s.entry_url, "label": s.label}
        for s in existing
        if s.scope_key != "default" and s.status != "skipped"
    )
    if "def discover_scopes" in code and not ctx.manifest.get("discovery_complete"):
        creds = config.site_credentials(ctx.site_id)
        result = sandbox_client.run_script(
            code,
            entry_url=ctx.entry_url,
            action="discover_scopes",
            timeout_seconds=60,
            headers=creds.get("headers") or {},
            cookies=creds.get("cookies") or "",
        )
        if result.get("ok"):
            sources.extend(result.get("scopes") or [])
            ctx.manifest = {**ctx.manifest, "discovery_complete": True}
        else:
            ctx.manifest = {**ctx.manifest, "discovery_warning": "栏目发现未完成，保留已知入口"}
    templates = {s.get("structure_key"): s for s in samples}
    # Prefer portable rules over selectors tied to a single URL or file ID.
    default = min(samples, key=lambda s: len((s.get("extraction") or {}).get("items_css", "")))
    for raw in sources:
        if not isinstance(raw, dict) or not isinstance(raw.get("entry_url"), str):
            continue
        try:
            url = url_utils.normalized_url(raw["entry_url"], strip_tracking=False)
        except ValueError:
            continue
        if (
            url in urls
            or url in skipped
            or "redacted" in url
            or url == ctx.entry_url
            or url_utils.url_host(url) != url_utils.url_host(ctx.entry_url)
        ):
            continue
        key = str(raw.get("scope_key") or "").strip()[:150]
        if not key or key in known or key in reserved and reserved[key] != url:
            key = "auto-" + hashlib.sha256(url.encode()).hexdigest()[:16]
        if key in known or key in reserved and reserved[key] != url:
            continue
        template = templates.get(str(raw.get("structure_key") or ""), default)
        if (template.get("probe_request") or {}).get("method", "GET") != "GET":
            continue
        rules = template.get("extraction") or {}
        known[key] = {
            "scope_key": key,
            "label": str(raw.get("label") or key)[:200],
            "entry_url": url,
            "extraction": rules,
            "structure_key": template.get("structure_key") or "",
            "evidence_ids": [],
            "probe_request": {"method": "GET", "url": url, "body": ""},
        }
        urls.add(url)
    return {**ctx.manifest, "scopes": list(known.values())}


def extend(ctx, result, code, summary, progress_cb):
    if not result["report"].get("allowed_scope_keys") or not ctx.manifest.get("scopes"):
        return result
    ctx.phase = "expansion"

    def progress(stage, detail, *_):
        if progress_cb:
            progress_cb(
                "expansion",
                f"补验第 {max(ctx.batch, 1)} 批 · {detail}",
                None,
                None,
                {"adapter_id": result["adapter_id"] if result["activated"] else None},
            )

    progress("discovery", "正在合并脚本发现的栏目")
    if requested(ctx):
        return result
    manifest = _expand_manifest(ctx, code)
    ctx.manifest = manifest
    ctx.persist()
    baseline = result["report"]
    # Failed scopes from earlier tasks may be retried, never the current round's failures.
    resumed = baseline is ctx.verification and result["adapter_id"] == ctx.resume_hint.get("adapter_id")
    tested = {r["scope_key"] for r in baseline["scope_results"] if r["passed"] or not resumed}
    with db_session() as db:
        targets = verifier._scope_targets(db, db.get(Site, ctx.site_id), manifest)
    planned = {s["scope_key"] for s in manifest["scopes"]}
    pending = [s["scope_key"] for s in targets if s["scope_key"] in planned - tested]
    pending.sort(key=lambda key: key not in baseline.get("untested_scopes", []))
    size = min(ctx.options["verify_scope_target"], ctx.options["verify_scope_limit"])
    while pending and ctx.remaining_probes("verification") and ctx.remaining() >= 3 and not requested(ctx):
        ctx.batch += 1
        keys, pending = pending[:size], pending[size:]
        result = verifier.verify_and_save_script(
            ctx.site_id,
            script_code=code,
            origin="agent_generated",
            strategy_summary=summary,
            existing_adapter_id=result["adapter_id"],
            manifest=manifest,
            activate_on_pass=True,
            progress_cb=progress,
            batch_keys=keys,
            baseline=baseline,
        )
        baseline = result["report"]
    if pending or ctx.collect_requested:
        result["stop_reason"] = (
            "已保存补验进度，可采集已通过栏目" if result["activated"] else "已保存候选，待继续补验"
        )
    return result


def repair_examples(report):
    groups = {}
    for row in report.get("scope_results", []):
        issues = " ".join(row.get("issues", []))
        if row["passed"] or re.search(
            r"timeout|timed out|connection|network|SSL|40[134]|429|50\d|超时|访问受限|登录|网络|预算|验证码|拒绝|栏目探测未成功",
            issues,
            re.IGNORECASE,
        ):
            continue
        groups.setdefault(
            re.sub(r"\d+", "#", issues)[:200],
            {"scope_key": row["scope_key"], "entry_url": row["entry_url"], "issues": issues[:500]},
        )
    return list(groups.values())[:6]
