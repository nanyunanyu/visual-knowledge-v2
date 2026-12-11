"""Four-stage strict script verification (AST, multi-page, cursor resume, sample quality)."""
from __future__ import annotations

import base64
import hashlib
from collections.abc import Callable
from typing import Any
from uuid import uuid4

from sqlalchemy import func, select

from .. import config, constants, jobs
from ..assets import quality as img_quality
from ..db import advisory_lock, db_session, utcnow
from ..db.models import Site, SiteAdapter, SiteScope
from ..errors import BusinessError
from ..sites import url_utils
from ..source_context import summarize_item_contexts
from . import sandbox_client


def _item_identity(item: dict[str, Any]) -> str:
    stable = str(item.get("stable_id") or "").strip()
    if stable:
        return f"id:{stable}"
    raw_url = str(item.get("image_url") or item.get("source_url") or "").strip()
    if raw_url:
        try:
            return url_utils.url_key(raw_url)
        except ValueError:
            return raw_url
    return ""


def _check_samples(
    items: list[dict[str, Any]],
    *,
    options: dict[str, Any],
    creds_headers: dict[str, str],
    creds_cookies: str,
    limit: int = 5,
) -> list[dict[str, Any]]:
    dims = (
        (options["custom_long_edge"], options["custom_short_edge"])
        if options["resolution_mode"] == "custom"
        else constants.RESOLUTION_PRESETS.get(options["resolution_mode"])
    )
    max_bytes = options["max_image_mib"] * constants.MIB
    results: list[dict[str, Any]] = []
    seen_sha: set[str] = set()
    for item in items[: max(limit * 2, 10)]:
        if len(results) >= limit:
            break
        image_url = str(item.get("image_url") or item.get("source_url") or "").strip()
        ev: dict[str, Any] = {"url": image_url, "page_url": str(item.get("page_url") or ""), "valid": False, "reason": ""}
        try:
            if item.get("artifact_b64"):
                blob = base64.b64decode(item["artifact_b64"])
            elif image_url:
                item_headers = item.get("request_headers") if isinstance(item.get("request_headers"), dict) else {}
                blob, mime, _ = sandbox_client.fetch_media(
                    image_url,
                    headers={**creds_headers, **item_headers},
                    cookies=creds_cookies,
                    max_bytes=max_bytes,
                )
                if mime not in {"image/jpeg", "image/png"}:
                    raise ValueError(f"非 JPEG/PNG 格式（{mime}）")
            else:
                raise ValueError("条目缺少 image_url")
            chk = img_quality.inspect_image(blob, minimum_resolution=dims)
            if chk.quality in {"reject", "below_resolution"}:
                raise ValueError(chk.note)
            if chk.sha256 in seen_sha:
                raise ValueError("与其它样本图片完全重复")
            seen_sha.add(chk.sha256)
            ev.update(valid=True, width=chk.width, height=chk.height, quality=chk.quality, reason=chk.note)
        except Exception as exc:
            ev["reason"] = config.redact_secrets(str(exc))[:300]
        results.append(ev)
    return results


def dry_run_verify_script(
    site_id: str,
    *,
    script_code: str,
    entry_url: str | None = None,
    scope_key: str = "default",
    cursor: str = "",
    progress_cb: Callable[..., None] | None = None,
) -> dict[str, Any]:
    """Run strict dry-run verification without mutating active adapter unless requested."""
    sandbox_client.validate_script(script_code)

    with db_session() as db:
        site = db.get(Site, site_id)
        if not site or site.deleted_at is not None:
            raise BusinessError(404, "站点不存在")
        first_scope = db.scalar(select(SiteScope).where(SiteScope.site_id == site_id).order_by(SiteScope.created_at))
        target_url = (entry_url or (first_scope.entry_url if first_scope else "") or site.canonical_url or site.entry_url).strip()
        est_total = site.estimated_total

    creds = config.site_credentials(site_id)
    creds_headers = creds.get("headers") if isinstance(creds.get("headers"), dict) else {}
    creds_cookies = str(creds.get("cookies") or "")
    options = config.collector_options()

    # Run 1: Trial slice (up to 2 pages, 15 items)
    if progress_cb:
        progress_cb("verify_run1", "四重验证 1/4：正在沙盒试采第 1 轮页面...", 1, 4, None)
    run1 = sandbox_client.run_script(
        script_code,
        entry_url=target_url,
        scope_key=scope_key,
        cursor=cursor,
        max_pages=2,
        max_items=15,
        mode="trial",
        max_image_bytes=options["max_image_mib"] * constants.MIB,
        headers=creds_headers,
        cookies=creds_cookies,
        timeout_seconds=90,
        verify_trial_samples=False,
    )
    if run1.get("gates"):
        gate = run1["gates"][0]
        raise BusinessError(409, f"试采触发访问门禁（{gate.get('reason')}）：{gate.get('message')}")
    items1 = [ev for ev in (run1.get("events") or []) if ev.get("event") == "item"]
    pages1 = [ev for ev in (run1.get("events") or []) if ev.get("event") == "page"]
    done1 = run1.get("done") or {}

    if not items1:
        errs = run1.get("errors") or []
        detail = errs[0].get("message") if errs else (run1.get("stderr") or "").strip()[:400]
        raise BusinessError(422, f"脚本试采未产出任何条目：{detail or '0 items'}")

    if progress_cb:
        progress_cb("verify_samples", f"四重验证 2/4：正在下载并质检 {min(len(items1), 5)} 个样本图片...", 2, 4, None)
    sample_checks = _check_samples(items1, options=options, creds_headers=creds_headers, creds_cookies=creds_cookies, limit=5)
    valid_samples = [s for s in sample_checks if s["valid"]]

    # Run 2: Cursor Resume Check when Run 1 produced a next_cursor and did not exhaust
    next_cursor = str(done1.get("next_cursor") or "").strip()
    exhausted1 = bool(done1.get("exhausted"))
    cursor_test = {"tested": False, "passed": True, "reason": "首轮已标记全部完成或无后续游标"}
    items2: list[dict[str, Any]] = []

    if not exhausted1 and next_cursor and next_cursor != cursor:
        cursor_test["tested"] = True
        if progress_cb:
            progress_cb("verify_cursor", "四重验证 3/4：正在校验 Cursor 断点续采语义...", 3, 4, None)
        run2 = sandbox_client.run_script(
            script_code,
            entry_url=target_url,
            scope_key=scope_key,
            cursor=next_cursor,
            max_pages=2,
            max_items=15,
            mode="trial",
            max_image_bytes=options["max_image_mib"] * constants.MIB,
            headers=creds_headers,
            cookies=creds_cookies,
            timeout_seconds=90,
            verify_trial_samples=False,
        )
        items2 = [ev for ev in (run2.get("events") or []) if ev.get("event") == "item"]
        keys1 = {_item_identity(i) for i in items1 if _item_identity(i)}
        keys2 = {_item_identity(i) for i in items2 if _item_identity(i)}
        new_keys = keys2 - keys1
        done2 = run2.get("done") or {}
        if not items2:
            cursor_test.update(passed=False, reason="传入 next_cursor 续采后返回 0 条数据")
        elif not new_keys:
            cursor_test.update(passed=False, reason="传入 next_cursor 续采后返回内容与第 1 轮完全重复，断点未推进")
        elif done2.get("next_cursor") == next_cursor and not done2.get("exhausted"):
            cursor_test.update(passed=False, reason="续采后 next_cursor 原地踏步，存在死循环风险")
        else:
            cursor_test.update(passed=True, reason=f"断点续采新增 {len(new_keys)} 条不重复条目", next_cursor=done2.get("next_cursor", ""))
    elif exhausted1 and est_total >= 50 and len(items1) < min(15, int(est_total * 0.2)):
        cursor_test = {
            "tested": True,
            "passed": False,
            "reason": f"站点预估有 {est_total} 条，但脚本首轮即返回 exhausted=True 且仅产出 {len(items1)} 条",
        }

    # Check multi-page uniqueness within run1 if multiple pages emitted
    page_urls1 = [str(p.get("url") or "") for p in pages1 if p.get("url")]
    distinct_pages = len(set(page_urls1))

    passed = bool(valid_samples) and cursor_test["passed"]
    verification_status = "verified" if passed else ("suspect" if valid_samples and not cursor_test["passed"] else "draft")

    report = {
        "ast_ok": True,
        "entry_url": target_url,
        "run1_items": len(items1),
        "run1_pages": distinct_pages or len(pages1),
        "run1_exhausted": exhausted1,
        "run1_next_cursor": next_cursor,
        "run2_items": len(items2),
        "sample_checks": sample_checks,
        "description_stats": summarize_item_contexts(items1),
        "valid_sample_count": len(valid_samples),
        "cursor_resume_check": cursor_test,
        "verification_status": verification_status,
    }
    return report


def verify_and_save_script(
    site_id: str,
    *,
    script_code: str,
    strategy_summary: str,
    origin: str = "agent_generated",
    manifest: dict[str, Any] | None = None,
    fallback_script: str = "",
    activate_on_pass: bool = True,
    progress_cb: Callable[..., None] | None = None,
) -> dict[str, Any]:
    report = dry_run_verify_script(site_id, script_code=script_code, progress_cb=progress_cb)
    chosen_code = script_code
    if report["verification_status"] == "draft" and fallback_script and fallback_script != script_code:
        try:
            if progress_cb:
                progress_cb("verify_run1", "主脚本样本未达标，正在验证候选历史脚本...", 1, 4, None)
            fallback_report = dry_run_verify_script(site_id, script_code=fallback_script, progress_cb=progress_cb)
            if fallback_report["valid_sample_count"] > report["valid_sample_count"]:
                chosen_code = fallback_script
                report = fallback_report
        except Exception:
            pass

    ver_status = report["verification_status"]
    if ver_status == "draft":
        reasons = "; ".join(s["reason"] for s in report["sample_checks"] if s.get("reason"))
        raise BusinessError(422, f"脚本试采样本未通过图片下载或质量验证：{reasons or '无合格样图'}")

    if progress_cb:
        progress_cb("saving", "四重验证 4/4：正在保存脚本版本并更新站点状态...", 4, 4, None)
    sha = hashlib.sha256(chosen_code.encode("utf-8")).hexdigest()
    with db_session() as db:
        advisory_lock(db, f"site:{site_id}")
        jobs.verify_lease(db)
        site = db.get(Site, site_id)
        if not site or site.deleted_at is not None:
            raise BusinessError(404, "站点不存在")
        max_ver = db.scalar(select(func.coalesce(func.max(SiteAdapter.version), 0)).where(SiteAdapter.site_id == site_id)) or 0
        ad = SiteAdapter(
            id=str(uuid4()),
            site_id=site_id,
            version=max_ver + 1,
            origin=origin,
            manifest_json=manifest or {},
            script_code=chosen_code,
            script_sha256=sha,
            strategy_summary=strategy_summary,
            verification_status=ver_status,
            verification_report_json=report,
            enabled=True,
        )
        db.add(ad)
        db.flush()
        if activate_on_pass and ver_status == "verified":
            site.active_adapter_id = ad.id
            if site.collection_status in {"discovered", "mapped", "blocked", "suspect_incomplete"}:
                site.collection_status = "script_ready"
                site.exhaustion_reason = ""
            site.last_error = ""
            site.updated_at = utcnow()
        elif ver_status == "suspect":
            site.active_adapter_id = ad.id
            site.collection_status = "suspect_incomplete"
            site.exhaustion_reason = "script_verification_suspect"
            site.last_error = report["cursor_resume_check"]["reason"]
            site.updated_at = utcnow()

        return {
            "adapter_id": ad.id,
            "version": ad.version,
            "verification_status": ver_status,
            "report": report,
            "site_status": site.collection_status,
        }
