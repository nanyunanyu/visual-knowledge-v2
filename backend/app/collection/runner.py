"""Site collection runner: multi-scope slicing, strict cursor preservation, and coverage checks."""
from __future__ import annotations

import base64
import logging
import time
from datetime import timedelta
from threading import Event
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field
from sqlalchemy import delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from .. import config, constants, jobs
from ..assets import quality as img_quality
from ..db import advisory_lock, db_session, utcnow
from ..db.models import CollectionRun, CollectionRunEvent, Job, Site, SiteAdapter, SiteScope, SiteScopePage, SiteSeenItem
from ..errors import BusinessError, SiteAccessBlocked
from ..sites import access, service as site_service, url_utils
from . import ingest, mapper, sandbox_client, script_author, verifier

logger = logging.getLogger(__name__)

SLICE_MAX_PAGES = 2
PREFETCH_MAX_ITEMS = 60
PREFETCH_MAX_BYTES = 48 * constants.MIB
DENIED_BURST_LIMIT = 5
PREFETCH_INTERVAL = 0.35
DENIED_RETRY_DELAY = 2.5
DENIED_SLICE_COOLDOWN = 8.0


class CancelledRun(Exception):
    pass


class CollectSiteInput(BaseModel):
    trigger_kind: str = Field(default="manual", pattern="^(initial|resume|manual|manual_retry)$")
    target_images: int = Field(default=0, ge=0, le=1_000_000)
    max_pages: int = Field(default=0, ge=0, le=2000)
    scope_ids: list[str] = Field(default_factory=list)


class ResumePartialFilters(BaseModel):
    q: str = ""
    category: str = ""
    needs_coverage_check: bool | None = None


def _resumable_site_ids(filters: ResumePartialFilters):
    active_statuses = ("queued", "running")
    has_work = select(SiteScope.id).where(
        SiteScope.site_id == Site.id,
        SiteScope.status.in_(("pending", "partial", "failed")),
        SiteAdapter.verified_scopes[SiteScope.scope_key].astext == SiteScope.entry_url,
    ).correlate(Site, SiteAdapter).exists()
    enabled_adapter = select(SiteAdapter.id).where(
        SiteAdapter.id == Site.active_adapter_id, SiteAdapter.enabled.is_(True),
        or_(SiteAdapter.verified_scopes.is_(None), has_work),
    ).exists()
    active_job = select(Job.id).where(
        Job.site_id == Site.id, Job.kind.in_(site_service.SITE_JOB_KINDS), Job.status.in_(active_statuses),
    ).exists()
    active_run = select(CollectionRun.id).where(
        CollectionRun.site_id == Site.id, CollectionRun.status.in_(active_statuses),
    ).exists()
    return select(Site.id).where(
        *site_service.site_filter_conditions(
            q=filters.q, category=filters.category, needs_coverage_check=filters.needs_coverage_check,
        ),
        Site.collection_status == "partial",
        access.automated_access_allowed(),
        enabled_adapter,
        ~active_job,
        ~active_run,
    )


def preview_partial_sites(filters: ResumePartialFilters) -> list[str]:
    with db_session() as db:
        return list(db.scalars(_resumable_site_ids(filters).order_by(Site.id)))


def resume_partial_sites(filters: ResumePartialFilters, site_ids: list[str]) -> dict[str, Any]:
    runs = []
    skipped = []
    for site_id in dict.fromkeys(site_ids):
        try:
            runs.append(queue_site_collection(site_id, trigger_kind="resume", partial_filters=filters))
        except BusinessError as exc:
            skipped.append({"site_id": site_id, "reason": exc.detail})
        except jobs.JobConflict as exc:
            skipped.append({"site_id": site_id, "reason": str(exc)})
        except Exception:
            logger.exception("Failed to queue partial site %s", site_id)
            skipped.append({"site_id": site_id, "reason": "入队失败，请重试"})
    return {"queued": len(runs), "runs": runs, "skipped": skipped}


def _log_run_event(run_id: str, stage: str, status: str, detail: str = "", *, scope_id: str | None = None) -> None:
    msg = config.redact_secrets(detail)[:2000]
    with db_session() as db:
        db.add(CollectionRunEvent(run_id=run_id, scope_id=scope_id, stage=stage, status=status, detail=msg))


def _check_run_active(run_id: str) -> None:
    with db_session() as db:
        run = db.get(CollectionRun, run_id)
        if not run or run.status == "cancelled":
            raise CancelledRun()


def _is_denied_error(exc: Exception) -> bool:
    m = str(exc)
    return "401" in m or "403" in m


def _is_transient_error(exc: Exception) -> bool:
    m = str(exc).lower()
    if any(c in m for c in ("401", "403", "404", "410", "超过大小上限")):
        return False
    return any(t in m for t in ("timeout", "timed out", "connection", "eof", "reset", "broken pipe", "429", "500", "502", "503", "504"))


def queue_site_mapping(site_id: str) -> dict[str, Any]:
    with db_session() as db:
        advisory_lock(db, f"site:{site_id}")
        site = db.get(Site, site_id)
        if not site or site.deleted_at is not None:
            raise BusinessError(404, "站点不存在")
        if site.access_policy == "manual":
            raise BusinessError(409, access.MANUAL_ACCESS_REASON)
        job_id = jobs.submit(db, "site_map", scope=f"site:{site_id}", site_id=site_id)
        return {"site_id": site_id, "job_id": job_id, "status": "queued"}


def queue_site_authoring(site_id: str, *, resume_report_id: str = "", fresh_start: bool = False, allow_access_retry: bool = True) -> dict[str, Any]:
    with db_session() as db:
        advisory_lock(db, f"site:{site_id}")
        site = db.get(Site, site_id)
        if not site or site.deleted_at is not None:
            raise BusinessError(404, "站点不存在")
        if site.access_policy == "manual":
            raise BusinessError(409, access.MANUAL_ACCESS_REASON)
        if site.access_block_reason and not allow_access_retry:
            raise SiteAccessBlocked(site.access_block_reason)
        job_id = jobs.submit(db, "site_author", scope=f"site:{site_id}", site_id=site_id, payload={"resume_report_id": resume_report_id, "fresh_start": fresh_start})
        return {"site_id": site_id, "job_id": job_id, "status": "queued"}


def queue_site_collection(
    site_id: str,
    *,
    trigger_kind: str = "manual",
    target_images: int = 0,
    max_pages: int = 0,
    scope_ids: list[str] | None = None,
    partial_filters: ResumePartialFilters | None = None,
) -> dict[str, Any]:
    with db_session() as db:
        advisory_lock(db, f"site:{site_id}")
        site = db.get(Site, site_id)
        if not site or site.deleted_at is not None:
            raise BusinessError(404, "站点不存在")
        if partial_filters is not None and db.scalar(_resumable_site_ids(partial_filters).where(Site.id == site_id)) is None:
            raise BusinessError(409, "站点已不符合当前筛选或续采条件")
        if site.access_policy == "manual":
            raise BusinessError(409, "站点已设为仅人工接入")
        if site.access_block_reason and trigger_kind not in ("manual", "manual_retry"):
            raise SiteAccessBlocked(site.access_block_reason)
        if site.active_adapter_id:
            adapter = db.get(SiteAdapter, site.active_adapter_id)
            if adapter and not adapter.enabled:
                raise BusinessError(409, "当前激活的采集脚本已停用，请先启用或切换版本")

        if scope_ids and site.active_adapter_id and adapter:
            scopes = db.scalars(select(SiteScope).where(SiteScope.site_id == site_id)).all()
            if not set(scope_ids).issubset({s.id for s in scopes if verifier.eligible(s, adapter)}):
                raise BusinessError(409, "所选栏目尚未验收或已跳过")
        return _enqueue(db, site, trigger_kind, target_images, max_pages, scope_ids)


def _enqueue(db, site, trigger_kind, target_images, max_pages, scope_ids):
    site_id = site.id
    run_id = str(uuid4())
    run = CollectionRun(
        id=run_id,
        site_id=site_id,
        adapter_id=site.active_adapter_id,
        trigger_kind=trigger_kind,
        status="queued",
        target_images=target_images,
    )
    db.add(run)
    db.flush()
    job_id = jobs.submit(
        db,
        "site_collect",
        scope=f"site:{site_id}",
        site_id=site_id,
        run_id=run_id,
        payload={"max_pages": max_pages, "scope_ids": scope_ids or []},
    )
    return {"site_id": site_id, "run_id": run_id, "job_id": job_id, "status": "queued"}


def _allowed_scopes(db, site, adapter_id, scope_ids):
    if (not site or site.deleted_at or site.access_policy == "manual" or site.access_block_reason
            or not adapter_id or adapter_id != site.active_adapter_id):
        raise BusinessError(409, "活动版本或站点状态已变化，请重新确认采集")
    ad = db.get(SiteAdapter, adapter_id)
    if not ad or not ad.enabled or not ad.verified_scopes:
        raise BusinessError(409, "尚无可采集的已验证栏目")
    scopes = db.scalars(select(SiteScope).where(SiteScope.site_id == site.id)).all()
    allowed = [sc.id for sc in scopes if verifier.eligible(sc, ad) and sc.status in {"pending", "partial", "failed"}]
    if not allowed or not set(scope_ids).issubset(allowed):
        raise BusinessError(409, "所选栏目已采完、已跳过或尚未验收")
    return scope_ids or allowed


def collect_after(site_id, job_id, payload):
    with db_session() as db:
        advisory_lock(db, f"site:{site_id}")
        job = db.get(Job, job_id, with_for_update=True)
        if not job or job.site_id != site_id or job.kind != "site_author":
            raise BusinessError(404, "补验任务不存在")
        request = payload.model_dump()
        saved = job.payload.get("collect_after")
        if saved:
            if request != saved["options"] or job.status not in ("running", "completed"):
                raise BusinessError(409, "交接参数或任务状态已变化")
            return {"job_id": job.id, "status": job.status}
        progress = (job.result or {}).get("progress", {})
        if job.status != "running" or progress.get("stage") != "expansion":
            raise BusinessError(409, "当前不在补验阶段")
        ad_id = progress.get("meta", {}).get("adapter_id")
        _allowed_scopes(db, db.get(Site, site_id), ad_id, payload.scope_ids)
        job.payload = {**job.payload, "collect_after": {"options": request, "adapter_id": ad_id}}
        return {"job_id": job.id, "status": job.status}


def handoff(db, job):
    request = job.payload.get("collect_after")
    if request:
        site = db.get(Site, job.site_id)
        opts = request["options"]
        ids = _allowed_scopes(db, site, request["adapter_id"], opts["scope_ids"])
        queued = _enqueue(db, site, opts["trigger_kind"], opts["target_images"], opts["max_pages"], ids)
        job.result = {**job.result, "collection": queued}


def cancel_run(run_id: str) -> dict[str, Any]:
    with db_session() as db:
        run = db.get(CollectionRun, run_id)
        if not run:
            raise BusinessError(404, "采集运行记录不存在")
        if run.status not in {"queued", "running"}:
            return {"ok": True, "status": run.status}
        run.status = "cancelled"
        run.finished_at = utcnow()
        job = db.scalar(select(jobs.repository.Job).where(jobs.repository.Job.run_id == run_id, jobs.repository.Job.status.in_(("queued", "running"))))
        if job:
            jobs.cancel(db, job.id, running=False)
        site = db.get(Site, run.site_id)
        if site:
            if site.collection_status == "collecting":
                site.collection_status = "partial"
                site.exhaustion_reason = "run_cancelled"
            if site.schedule_enabled:
                cooldown = utcnow() + timedelta(minutes=30)
                if site.next_run_at is None or site.next_run_at < cooldown:
                    site.next_run_at = cooldown
            site.updated_at = utcnow()
        collecting_scopes = db.scalars(
            select(SiteScope).where(SiteScope.site_id == run.site_id, SiteScope.status == "collecting")
        ).all()
        for sc in collecting_scopes:
            sc.status = "partial" if sc.cursor else "pending"
            sc.updated_at = utcnow()
        return {"ok": True, "status": "cancelled"}


def cancel_site_job(job_id: str) -> dict[str, Any]:
    with db_session() as db:
        job = db.get(jobs.repository.Job, job_id)
        if not job:
            raise BusinessError(404, "任务不存在")
        if job.status not in {"queued", "running"}:
            return {"ok": True, "status": job.status}
        if job.kind == "site_collect" and job.run_id:
            run_id = job.run_id
        else:
            if job.kind not in {"site_map", "site_author", "site_verify"}:
                raise BusinessError(409, "该任务类型不支持在此取消")
            ok = jobs.cancel(db, job_id, running=True)
            if ok:
                from ..db.models import PreparationReport
                db.execute(update(PreparationReport).where(PreparationReport.job_id == job_id, PreparationReport.status == "running").values(status="cancelled", updated_at=utcnow()))
                db.execute(delete(jobs.repository.JobOutbox).where(jobs.repository.JobOutbox.job_id == job_id))
            return {"ok": True, "status": "cancelled" if ok else job.status}
    return cancel_run(run_id)


def enqueue_due_scheduled_site() -> str | None:
    now = utcnow()
    with db_session() as db:
        advisory_lock(db, "schedule-dispatcher")
        site = db.scalar(
            select(Site)
            .where(
                Site.deleted_at.is_(None),
                Site.schedule_enabled.is_(True),
                access.automated_access_allowed(),
                Site.collection_status.in_(("script_ready", "partial", "exhausted")),
                Site.active_adapter_id.is_not(None),
                (Site.next_run_at.is_(None) | (Site.next_run_at <= now)),
            )
            .order_by(Site.next_run_at.asc().nullsfirst(), Site.id)
            .limit(1)
        )
        if not site:
            return None
        active = db.scalar(select(CollectionRun.id).where(CollectionRun.site_id == site.id, CollectionRun.status.in_(("queued", "running"))))
        if active:
            return None
        adapter = db.get(SiteAdapter, site.active_adapter_id)
        if not adapter or not adapter.enabled:
            return None

        run_id = str(uuid4())
        db.add(CollectionRun(id=run_id, site_id=site.id, adapter_id=adapter.id, trigger_kind="scheduled", status="queued"))
        try:
            jobs.submit(db, "site_collect", scope=f"site:{site.id}", site_id=site.id, run_id=run_id, payload={})
        except jobs.JobConflict:
            db.rollback()
            return None
        return run_id


def _prefetch_media(
    run_id: str,
    site_id: str,
    items: list[dict[str, Any]],
    *,
    max_bytes: int,
    creds_headers: dict[str, str],
    creds_cookies: str,
    max_items: int,
) -> tuple[dict[str, tuple[str, Any]], bool]:
    prefetched: dict[str, tuple[str, Any]] = {}
    if max_items <= 0:
        return prefetched, False
    total_bytes = 0
    budget = 0
    consecutive_denied = 0
    denied_burst = False

    for item in items:
        if budget >= max_items or total_bytes >= PREFETCH_MAX_BYTES:
            break
        _check_run_active(run_id)
        if item.get("artifact_b64") or item.get("capture_method") in sandbox_client.ELEMENT_METHODS:
            continue
        raw_url = str(item.get("image_url") or item.get("source_url") or "").strip()
        if not raw_url or raw_url in prefetched:
            continue
        keys = set()
        try:
            keys.add(url_utils.url_key(raw_url))
        except ValueError:
            keys.add(f"raw:{raw_url[:300]}")
        stable = str(item.get("stable_id") or "").strip()[:300]
        if stable:
            keys.add(f"id:script:{stable}")
        with db_session() as db:
            seen = db.scalar(select(SiteSeenItem.item_key).where(SiteSeenItem.site_id == site_id, SiteSeenItem.item_key.in_(keys)).limit(1))
        if seen:
            continue

        if budget > 0:
            time.sleep(PREFETCH_INTERVAL)
        item_headers = item.get("request_headers") if isinstance(item.get("request_headers"), dict) else {}
        try:
            blob, mime, resolved = sandbox_client.fetch_media(
                raw_url,
                headers={**creds_headers, **item_headers},
                cookies=creds_cookies,
                max_bytes=max_bytes,
            )
            prefetched[raw_url] = ("ok", (blob, mime, resolved))
            total_bytes += len(blob)
            budget += 1
            consecutive_denied = 0
        except Exception as exc:
            prefetched[raw_url] = ("err", exc)
            budget += 1
            if _is_denied_error(exc):
                consecutive_denied += 1
                if consecutive_denied >= DENIED_BURST_LIMIT:
                    denied_burst = True
                    break
            else:
                consecutive_denied = 0
    return prefetched, denied_burst


def _persist_scope_checkpoint(
    *,
    site_id: str,
    scope_id: str,
    run_id: str,
    status: str,
    cursor: str,
    last_error: str,
    retry_pages: set[str],
    delta_pages: int = 0,
    delta_discovered: int = 0,
    delta_filtered_quality: int = 0,
    delta_failed_items: int = 0,
    new_clean_pages: set[str] | None = None,
) -> None:
    now = utcnow()
    with db_session() as db:
        advisory_lock(db, f"site:{site_id}")
        sc = db.get(SiteScope, scope_id)
        if sc:
            sc.discovered_items += delta_discovered
            sc.pages_scanned += delta_pages
            sc.last_run_at = now
            sc.retry_pages_json = sorted(retry_pages)[:500]
            sc.status = status
            sc.cursor = cursor
            sc.last_error = last_error[:1000] if last_error else ""
            sc.updated_at = now
        if new_clean_pages:
            db.execute(
                pg_insert(SiteScopePage)
                .values([{"scope_id": scope_id, "url": u} for u in new_clean_pages])
                .on_conflict_do_nothing()
            )
        if delta_discovered or delta_filtered_quality or delta_failed_items:
            s = db.get(Site, site_id)
            if s:
                s.discovered_count += delta_discovered
                s.filtered_quality_count += delta_filtered_quality
                s.retryable_failed_count += delta_failed_items
        if delta_pages or delta_discovered or delta_filtered_quality or delta_failed_items:
            r = db.get(CollectionRun, run_id)
            if r:
                r.pages_scanned += delta_pages
                r.items_discovered += delta_discovered
                r.items_filtered_quality += delta_filtered_quality
                r.items_failed += delta_failed_items


def _run_scope_collection(
    *,
    run_id: str,
    site: dict[str, Any],
    scope: dict[str, Any],
    adapter: dict[str, Any],
    options: dict[str, Any],
    creds_headers: dict[str, str],
    creds_cookies: str,
    remaining_pages: int,
    remaining_target_images: int,
) -> dict[str, Any]:
    site_id = site["id"]
    scope_id = scope["id"]
    script_code = adapter["script_code"]
    image_limit = options["max_image_mib"] * constants.MIB
    dims = (
        (options["custom_long_edge"], options["custom_short_edge"])
        if options["resolution_mode"] == "custom"
        else constants.RESOLUTION_PRESETS.get(options["resolution_mode"])
    )

    with db_session() as db:
        completed_pages = set(db.scalars(select(SiteScopePage.url).where(SiteScopePage.scope_id == scope_id)).all())

    slice_cursor = scope["cursor"] or ""
    pages_scanned = 0
    ingested = 0
    discovered = 0
    deduped = 0
    filtered_quality = 0
    failed_items = 0
    retry_pages: set[str] = set(scope.get("retry_pages") or [])
    scope_exhausted = False
    hit_target = False
    hit_gate = ""
    access_gate = False
    consecutive_all_denied = 0

    entered_loop = False
    final_persisted = False
    slice_pages = 0
    slice_discovered = 0
    slice_filtered_quality = 0
    slice_failed_items = 0
    slice_new_clean_pages: set[str] = set()

    def _reset_slice_deltas() -> None:
        nonlocal slice_pages, slice_discovered, slice_filtered_quality, slice_failed_items, slice_new_clean_pages
        slice_pages = 0
        slice_discovered = 0
        slice_filtered_quality = 0
        slice_failed_items = 0
        slice_new_clean_pages = set()

    try:
        while pages_scanned < remaining_pages and (remaining_target_images == 0 or ingested < remaining_target_images):
            _check_run_active(run_id)
            if not entered_loop:
                entered_loop = True
                with db_session() as db:
                    advisory_lock(db, f"site:{site_id}")
                    sc = db.get(SiteScope, scope_id)
                    if sc:
                        sc.status = "collecting"
                        sc.last_error = ""
                        sc.updated_at = utcnow()

            _reset_slice_deltas()
            slice_limit = 1 if (remaining_target_images > 0 and (remaining_target_images - ingested) <= 20) else min(SLICE_MAX_PAGES, remaining_pages - pages_scanned)
            run_res = sandbox_client.run_script(
                script_code,
                entry_url=scope["entry_url"],
                scope_key=scope["scope_key"],
                cursor=slice_cursor,
                max_pages=slice_limit,
                max_items=0,
                mode="collect",
                max_image_bytes=image_limit,
                headers=creds_headers,
                cookies=creds_cookies,
                completed_urls=list(completed_pages),
                timeout_seconds=360,
                verify_trial_samples=False,
            )

            events = run_res.get("events") or []
            gates = run_res.get("gates") or []
            errors = run_res.get("errors") or []
            items = [ev for ev in events if ev.get("event") == "item"]
            missing = sum(1 for ev in events if ev.get("event") == "skip" and ev.get("reason") == "missing_image")
            if missing:
                _log_run_event(run_id, "missing_image", "skipped", f"来源记录缺少必要图片数据，跳过 {missing} 条", scope_id=scope_id)
            pages = [ev for ev in events if ev.get("event") == "page"]
            done = run_res.get("done") or {}

            if gates:
                operator_gate = next((gate for gate in gates if gate.get("reason") in ("login", "captcha", "paywall")), None)
                gate = operator_gate or gates[0]
                access_gate = operator_gate is not None
                hit_gate = f"{gate.get('reason') or 'gate'}: {gate.get('message') or '访问受阻'}"
                break

            if not items and (not run_res.get("ok") or errors):
                err_msg = errors[0].get("message") if errors else (run_res.get("stderr") or "")[:300]
                raise ValueError(f"脚本执行异常：{err_msg or '未产出条目'}")

            prefetch_cap = min(PREFETCH_MAX_ITEMS, remaining_target_images - ingested) if remaining_target_images > 0 else PREFETCH_MAX_ITEMS
            prefetched, _ = _prefetch_media(
                run_id,
                site_id,
                items,
                max_bytes=image_limit,
                creds_headers=creds_headers,
                creds_cookies=creds_cookies,
                max_items=prefetch_cap,
            )

            slice_denied = 0
            slice_non_denied = 0
            has_unprocessed_slice_items = False
            for idx, item in enumerate(items):
                _check_run_active(run_id)
                if remaining_target_images > 0 and ingested >= remaining_target_images:
                    hit_target = True
                    has_unprocessed_slice_items = True
                    break

                raw_url = str(item.get("image_url") or item.get("source_url") or "").strip()
                item_page = str(item.get("page_url") or scope["entry_url"]).strip()
                discovered += 1
                slice_discovered += 1

                keys: set[str] = set()
                if raw_url:
                    try:
                        keys.add(url_utils.url_key(raw_url))
                    except ValueError:
                        keys.add(f"raw:{raw_url[:300]}")
                stable = str(item.get("stable_id") or "").strip()[:300]
                if stable:
                    keys.add(f"id:script:{stable}")

                if keys:
                    with db_session() as db:
                        seen = db.scalar(select(SiteSeenItem.item_key).where(SiteSeenItem.site_id == site_id, SiteSeenItem.item_key.in_(keys)).limit(1))
                    if seen:
                        slice_non_denied += 1
                        continue

                try:
                    if item.get("capture_method") in sandbox_client.ELEMENT_METHODS:
                        blob, mime, resolved = b"", "", raw_url or item_page
                    elif item.get("artifact_b64"):
                        blob = base64.b64decode(item["artifact_b64"])
                        mime = "image/png" if blob.startswith(b"\x89PNG\r\n\x1a\n") else "image/jpeg"
                        resolved = raw_url or item_page
                    elif raw_url in prefetched:
                        tag, payload = prefetched[raw_url]
                        if tag == "err":
                            raise payload
                        blob, mime, resolved = payload
                    elif raw_url:
                        item_headers = item.get("request_headers") if isinstance(item.get("request_headers"), dict) else {}
                        blob, mime, resolved = sandbox_client.fetch_media(
                            raw_url,
                            headers={**creds_headers, **item_headers},
                            cookies=creds_cookies,
                            max_bytes=image_limit,
                        )
                    else:
                        raise ValueError("缺少图片 URL")

                    if resolved:
                        try:
                            keys.add(url_utils.url_key(resolved))
                        except ValueError:
                            keys.add(f"raw:{resolved[:300]}")

                    blob, provenance, original_svg = sandbox_client.prepare_media(
                        item, blob, mime, limit=image_limit, dims=dims, headers=creds_headers,
                        cookies=creds_cookies, strict=adapter.get("strict_capture", False))
                    chk = img_quality.inspect_image(blob, minimum_resolution=dims)
                    if chk.quality in {"reject", "below_resolution"}:
                        filtered_quality += 1
                        slice_filtered_quality += 1
                        slice_non_denied += 1
                        outcome_tag = "below_resolution" if chk.quality == "below_resolution" else "unsuitable"
                        ingest.record_observation(site_id=site_id, run_id=run_id, sha256=chk.sha256, image_url=resolved, outcome=outcome_tag, detail=chk.note, seen_keys=keys)
                        continue

                    target_ctx = {"subject": site["target_subject"], "topic": site["target_topic"]}
                    outcome, _asset_id = ingest.ingest_item_bytes(
                        site_id=site_id,
                        scope_id=scope_id,
                        run_id=run_id,
                        adapter_version=adapter["version"],
                        item=item,
                        resolved_url=resolved,
                        blob=blob,
                        capture=provenance,
                        original_svg=original_svg,
                        check=chk,
                        site_name=site["name"],
                        site_license=site["license"],
                        target_context=target_ctx,
                        auto_process_ai=site["auto_process_ai"],
                        seen_keys=keys,
                    )
                    slice_non_denied += 1
                    if outcome == "collected":
                        ingested += 1
                        if remaining_target_images > 0 and ingested >= remaining_target_images:
                            hit_target = True
                            has_unprocessed_slice_items = idx < (len(items) - 1)
                            break
                    elif outcome in {"duplicate", "pixel_duplicate"}:
                        deduped += 1
                except Exception as exc:
                    if _is_denied_error(exc):
                        slice_denied += 1
                        failed_items += 1
                        slice_failed_items += 1
                        if item_page:
                            retry_pages.add(item_page)
                    elif _is_transient_error(exc):
                        failed_items += 1
                        slice_failed_items += 1
                        if item_page:
                            retry_pages.add(item_page)
                    else:
                        failed_items += 1
                        slice_failed_items += 1
                        ingest.record_observation(site_id=site_id, run_id=run_id, image_url=raw_url, outcome="unsuitable", detail=str(exc), seen_keys=keys)

            slice_page_urls = [str(p.get("url") or "").strip() for p in pages if p.get("url")]
            if not has_unprocessed_slice_items:
                for u in slice_page_urls:
                    if u not in retry_pages:
                        completed_pages.add(u)
                        slice_new_clean_pages.add(u)
            slice_pages = max(len(slice_page_urls), 1 if (items or pages) else 0)
            pages_scanned += slice_pages

            stop_scope = False
            if slice_non_denied > 0:
                consecutive_all_denied = 0
            elif slice_denied >= DENIED_BURST_LIMIT:
                consecutive_all_denied += 1
                if consecutive_all_denied >= 2:
                    hit_gate = "连续遇到 403/401 限流拦截，保留断点暂停"
                    stop_scope = True

            if not stop_scope:
                if hit_target:
                    # IMPORTANT: Never wipe slice_cursor when stopping early due to target_images!
                    # Only advance to next_cursor when every item in this slice has been processed.
                    if not has_unprocessed_slice_items:
                        if isinstance(done, dict) and done.get("exhausted") is True and not retry_pages:
                            scope_exhausted = True
                            slice_cursor = ""
                            hit_target = False
                        elif isinstance(done, dict) and done.get("next_cursor"):
                            slice_cursor = str(done.get("next_cursor"))
                    stop_scope = True
                elif isinstance(done, dict) and done.get("exhausted") is True:
                    scope_exhausted = not bool(retry_pages)
                    if scope_exhausted:
                        slice_cursor = ""
                    stop_scope = True
                else:
                    next_c = str(done.get("next_cursor") or "") if isinstance(done, dict) else ""
                    if not next_c or next_c == slice_cursor:
                        if pages and len(pages) >= slice_limit and pages[-1].get("cursor"):
                            next_c = str(pages[-1]["cursor"])
                        else:
                            scope_exhausted = not bool(retry_pages)
                            if scope_exhausted:
                                slice_cursor = ""
                            stop_scope = True
                    if not stop_scope:
                        slice_cursor = next_c

            will_finish = (
                stop_scope
                or pages_scanned >= remaining_pages
                or (remaining_target_images > 0 and ingested >= remaining_target_images)
            )
            if will_finish:
                if hit_gate:
                    next_status = "partial" if (slice_cursor or ingested > 0 or pages_scanned > 0) else "failed"
                    next_error = hit_gate
                elif scope_exhausted:
                    next_status = "exhausted"
                    slice_cursor = ""
                    next_error = ""
                else:
                    next_status = "partial"
                    next_error = ""
            else:
                next_status = "collecting"
                next_error = ""

            # Persist checkpoint after every completed slice so mid-run errors never lose cursor or scan stats.
            _persist_scope_checkpoint(
                site_id=site_id,
                scope_id=scope_id,
                run_id=run_id,
                status=next_status,
                cursor=slice_cursor,
                last_error=next_error,
                retry_pages=retry_pages,
                delta_pages=slice_pages,
                delta_discovered=slice_discovered,
                delta_filtered_quality=slice_filtered_quality,
                delta_failed_items=slice_failed_items,
                new_clean_pages=slice_new_clean_pages,
            )
            _reset_slice_deltas()
            if will_finish:
                final_persisted = True
                break

        if entered_loop and not final_persisted:
            if hit_gate:
                final_status = "partial" if (slice_cursor or ingested > 0 or pages_scanned > 0) else "failed"
                final_error = hit_gate
            elif scope_exhausted:
                final_status = "exhausted"
                slice_cursor = ""
                final_error = ""
            else:
                final_status = "partial"
                final_error = ""
            _persist_scope_checkpoint(
                site_id=site_id,
                scope_id=scope_id,
                run_id=run_id,
                status=final_status,
                cursor=slice_cursor,
                last_error=final_error,
                retry_pages=retry_pages,
                delta_pages=slice_pages,
                delta_discovered=slice_discovered,
                delta_filtered_quality=slice_filtered_quality,
                delta_failed_items=slice_failed_items,
                new_clean_pages=slice_new_clean_pages,
            )
            _reset_slice_deltas()
    except CancelledRun:
        if entered_loop and not final_persisted:
            has_progress = bool(slice_cursor or ingested > 0 or pages_scanned > 0)
            _persist_scope_checkpoint(
                site_id=site_id,
                scope_id=scope_id,
                run_id=run_id,
                status="partial" if has_progress else "pending",
                cursor=slice_cursor,
                last_error="",
                retry_pages=retry_pages,
                delta_pages=slice_pages,
                delta_discovered=slice_discovered,
                delta_filtered_quality=slice_filtered_quality,
                delta_failed_items=slice_failed_items,
                new_clean_pages=slice_new_clean_pages,
            )
            _reset_slice_deltas()
        raise
    except Exception as exc:
        if entered_loop and not final_persisted:
            has_progress = bool(slice_cursor or ingested > 0 or pages_scanned > 0)
            _persist_scope_checkpoint(
                site_id=site_id,
                scope_id=scope_id,
                run_id=run_id,
                status="partial" if has_progress else "failed",
                cursor=slice_cursor,
                last_error=config.redact_secrets(str(exc))[:1000],
                retry_pages=retry_pages,
                delta_pages=slice_pages,
                delta_discovered=slice_discovered,
                delta_filtered_quality=slice_filtered_quality,
                delta_failed_items=slice_failed_items,
                new_clean_pages=slice_new_clean_pages,
            )
            _reset_slice_deltas()
        raise

    return {
        "scope_id": scope_id,
        "pages_scanned": pages_scanned,
        "ingested": ingested,
        "discovered": discovered,
        "deduped": deduped,
        "filtered_quality": filtered_quality,
        "failed_items": failed_items,
        "exhausted": scope_exhausted,
        "hit_target": hit_target,
        "hit_gate": hit_gate,
        "access_gate": access_gate,
    }


def execute_site_collection(run_id: str, *, max_pages_override: int = 0, scope_ids: list[str] | None = None) -> dict[str, Any]:
    with db_session() as db:
        run = db.get(CollectionRun, run_id)
        if not run:
            raise BusinessError(404, "运行任务不存在")
        if run.status == "cancelled":
            raise CancelledRun()
        site = db.get(Site, run.site_id)
        if not site or site.deleted_at is not None:
            raise BusinessError(404, "站点不存在")

        run.status = "running"
        run.started_at = utcnow()
        site.exhaustion_reason = ""
        site.last_error = ""
        site_id = site.id
        adapter_id = run.adapter_id or site.active_adapter_id

    # Auto-map and auto-author if site doesn't have an active adapter yet
    if not adapter_id:
        last_prep_stage = ""

        def _prep_progress(
            stage: str,
            detail: str,
            processed: int | None = None,
            total: int | None = None,
            meta: dict[str, Any] | None = None,
        ) -> None:
            nonlocal last_prep_stage
            _check_run_active(run_id)
            jobs.report_progress(processed=processed, total=total, stage=stage, detail=detail, meta=meta)
            if stage and stage != last_prep_stage and detail:
                last_prep_stage = stage
                _log_run_event(run_id, stage, "running", detail)

        _log_run_event(run_id, "author", "running", "站点尚无脚本，开始盘点、编写和验收")
        auth_res = script_author.author_site_script(site_id, progress_cb=_prep_progress)
        if auth_res.get("merged_into"):
            with db_session() as db:
                r = db.get(CollectionRun, run_id)
                if r:
                    r.status = "succeeded"
                    r.summary = f"入口与已登记站点 {auth_res['merged_into']} 一致"
                    r.finished_at = utcnow()
            return auth_res
        if not auth_res.get("activated"):
            raise BusinessError(422, "候选未通过完整验收，已保留脚本和准备报告")
        adapter_id = auth_res["adapter_id"]

    with db_session() as db:
        site = db.get(Site, site_id)
        adapter = db.get(SiteAdapter, adapter_id)
        if not site or not adapter or not adapter.enabled:
            raise BusinessError(409, "采集脚本不可用或已停用")
        site.collection_status = "collecting"
        run = db.get(CollectionRun, run_id)
        if run:
            run.adapter_id = adapter.id

        # If script has discover_scopes(ctx) and only default scope exists, optionally expand scopes
        scopes_all = db.scalars(select(SiteScope).where(SiteScope.site_id == site_id).order_by(SiteScope.created_at)).all()
        if len(scopes_all) <= 1 and "def discover_scopes" in adapter.script_code:
            creds = config.site_credentials(site_id)
            disc = sandbox_client.run_script(
                adapter.script_code,
                entry_url=site.canonical_url or site.entry_url,
                action="discover_scopes",
                headers=creds.get("headers") if isinstance(creds.get("headers"), dict) else {},
                cookies=str(creds.get("cookies") or ""),
                timeout_seconds=60,
            )
            for idx, sc_raw in enumerate(disc.get("scopes") or []):
                sc_url = str(sc_raw.get("entry_url") or "").strip()
                sc_key = str(sc_raw.get("scope_key") or f"discovered-{idx + 1}").strip()[:150]
                if sc_url and not any(s.scope_key == sc_key for s in scopes_all):
                    db.add(
                        SiteScope(
                            id=str(uuid4()),
                            site_id=site_id,
                            scope_key=sc_key,
                            label=str(sc_raw.get("label") or sc_key)[:200],
                            entry_url=sc_url,
                            estimated_items=max(0, int(sc_raw.get("estimated_items") or 0)),
                        )
                    )
            db.flush()
            scopes_all = db.scalars(select(SiteScope).where(SiteScope.site_id == site_id).order_by(SiteScope.created_at)).all()

        scopes_all = [sc for sc in scopes_all if verifier.eligible(sc, adapter)]
        if scope_ids and not set(scope_ids).issubset({s.id for s in scopes_all}):
            raise BusinessError(409, "所选栏目尚未验收或已跳过")
        if scope_ids:
            target_scopes = [s for s in scopes_all if s.id in set(scope_ids)]
        else:
            target_scopes = [s for s in scopes_all if s.status in {"pending", "partial", "failed"}]
            if not target_scopes and run and run.trigger_kind == "scheduled":
                # Scheduled refresh on exhausted site scans entry pages for new items
                target_scopes = [s for s in scopes_all if s.status != "skipped"]

        site_snap = {
            "id": site.id,
            "name": site.name,
            "license": site.license,
            "estimated_total": site.estimated_total,
            "target_subject": site.target_subject,
            "target_topic": site.target_topic,
            "auto_process_ai": site.auto_process_ai,
        }
        adapter_snap = {"strict_capture": adapter.verified_scopes is not None, "id": adapter.id, "version": adapter.version, "script_code": adapter.script_code}
        scopes_snap = [site_service._scope_dict(s) for s in target_scopes]
        target_images = run.target_images if run else 0

    options = config.collector_options()
    creds = config.site_credentials(site_id)
    creds_headers = creds.get("headers") if isinstance(creds.get("headers"), dict) else {}
    creds_cookies = str(creds.get("cookies") or "")
    max_pages_budget = max_pages_override or options["max_pages_per_run"]

    pages_used = 0
    total_ingested = 0
    hit_gate = ""
    access_gate = False
    hit_target = False

    _log_run_event(run_id, "collect", "running", f"开始执行 {len(scopes_snap)} 个采集域（脚本 v{adapter_snap['version']}）")

    for sc in scopes_snap:
        if pages_used >= max_pages_budget:
            break
        if target_images > 0 and total_ingested >= target_images:
            hit_target = True
            break
        res = _run_scope_collection(
            run_id=run_id,
            site=site_snap,
            scope=sc,
            adapter=adapter_snap,
            options=options,
            creds_headers=creds_headers,
            creds_cookies=creds_cookies,
            remaining_pages=max_pages_budget - pages_used,
            remaining_target_images=(target_images - total_ingested) if target_images > 0 else 0,
        )
        pages_used += res["pages_scanned"]
        total_ingested += res["ingested"]
        if res["hit_target"]:
            hit_target = True
            break
        if res["hit_gate"]:
            hit_gate = res["hit_gate"]
            access_gate = res["access_gate"]
            break

    # Compute final site coverage & exhaustion status cleanly across ALL scopes of the site
    with db_session() as db:
        advisory_lock(db, f"site:{site_id}")
        site = db.get(Site, site_id)
        run = db.get(CollectionRun, run_id)
        all_scopes = db.scalars(select(SiteScope).where(SiteScope.site_id == site_id)).all()
        active_scopes = [s for s in all_scopes if s.status != "skipped"]
        pending_review = any(not verifier.eligible(sc, adapter) for sc in active_scopes)
        runnable_done = all(sc.status == "exhausted" for sc in active_scopes if verifier.eligible(sc, adapter))
        all_exhausted = not pending_review and bool(active_scopes) and all(s.status == "exhausted" for s in active_scopes)

        final_site_status = "partial"
        reason = ""
        if hit_gate and site.ingested_count == 0 and site.discovered_count == 0:
            final_site_status = "blocked"
            reason = hit_gate
        elif hit_gate:
            final_site_status = "partial"
            reason = f"遇访问限制暂停：{hit_gate}"
        elif hit_target or pages_used >= max_pages_budget:
            final_site_status = "partial"
            reason = "达到本轮限额，已保留全部游标断点等待续采"
        elif pending_review and runnable_done:
            reason = "可运行栏目已结束，其余栏目待核查"
        elif all_exhausted:
            # Coverage sanity guard: detect silent under-collection vs estimated_total
            if site.estimated_total >= 50 and site.discovered_count < max(10, int(site.estimated_total * 0.2)):
                final_site_status = "suspect_incomplete"
                reason = f"全部分页已结束，但仅发现 {site.discovered_count} 条，远低于预估总量 {site.estimated_total}，疑似脚本漏采"
            else:
                final_site_status = "exhausted"
                reason = "所有已盘点 Scope 均已遍历完毕且无待重试失败页"
        else:
            final_site_status = "partial"
            reason = "仍有未完成或待重试的采集域"

        site.collection_status = final_site_status
        if access_gate:
            site.access_block_reason = config.redact_secrets(hit_gate)[:1000]
        elif not hit_gate and (all_exhausted or (pages_used > 0 and not scope_ids)):
            site.access_block_reason = ""
        site.exhaustion_reason = reason
        site.needs_coverage_check = pending_review or final_site_status == "suspect_incomplete"
        site.last_run_at = utcnow()
        if site.schedule_enabled:
            if final_site_status == "partial" and not (pending_review and runnable_done):
                if hit_gate:
                    delay = timedelta(minutes=30)
                elif pages_used == 0 and not hit_target:
                    delay = timedelta(minutes=15)
                else:
                    delay = timedelta(minutes=2)
            else:
                delay = timedelta(days=site.schedule_interval_days)
            site.next_run_at = utcnow() + delay
        site.updated_at = utcnow()

        run_status = "suspect_incomplete" if final_site_status == "suspect_incomplete" else ("succeeded" if final_site_status == "exhausted" else "partial")
        if run:
            run.status = run_status
            run.finished_at = utcnow()
            run.summary = (
                f"扫描 {run.pages_scanned} 页，发现 {run.items_discovered} 条，新增入库 {run.items_ingested} 张，"
                f"去重跳过 {run.items_deduped} 张，质检淘汰 {run.items_filtered_quality} 张；结论：{reason}"
            )
        _log_run_event(run_id, "complete", run_status, run.summary if run else reason)
        effective_status = "blocked" if access.access_block_reason(site) else final_site_status
        return {"run_id": run_id, "site_status": effective_status, "run_status": run_status, "reason": reason}


def _job_progress_reporter(
    stage: str,
    detail: str,
    processed: int | None = None,
    total: int | None = None,
    meta: dict[str, Any] | None = None,
) -> None:
    jobs.report_progress(processed=processed, total=total, stage=stage, detail=detail, meta=meta, check_lease=True)


def _handle_site_map(job: dict[str, Any]):
    res = mapper.map_site(job["site_id"], progress_cb=_job_progress_reporter)
    return "completed", "", res


def _handle_site_author(job: dict[str, Any]):
    res = script_author.author_site_script(job["site_id"], progress_cb=_job_progress_reporter, resume_report_id=job.get("payload", {}).get("resume_report_id", ""), fresh_start=job.get("payload", {}).get("fresh_start", False))
    return "completed", "", res


def _handle_site_collect(job: dict[str, Any]):
    try:
        res = execute_site_collection(
            job["run_id"],
            max_pages_override=int(job.get("payload", {}).get("max_pages") or 0),
            scope_ids=job.get("payload", {}).get("scope_ids") or None,
        )
        return "completed", "", res
    except CancelledRun:
        return "cancelled", "运行已取消", None


def queue_adapter_verification(site_id: str, adapter_id: str, *, activate_on_pass: bool = False) -> dict[str, Any]:
    with db_session() as db:
        advisory_lock(db, f"site:{site_id}")
        site = db.get(Site, site_id)
        adapter = db.get(SiteAdapter, adapter_id)
        if not site or site.deleted_at is not None or not adapter or adapter.site_id != site_id:
            raise BusinessError(404, "站点或脚本版本不存在")
        job_id = jobs.submit(db, "site_verify", scope=f"site:{site_id}", site_id=site_id, payload={"adapter_id": adapter_id, "activate_on_pass": activate_on_pass})
        return {"job_id": job_id, "site_id": site_id, "status": "queued"}


def _handle_site_verify(job: dict[str, Any]):
    with db_session() as db:
        ad = db.get(SiteAdapter, job["payload"]["adapter_id"])
        if not ad or ad.site_id != job["site_id"]:
            raise BusinessError(404, "脚本版本不存在")
    res = verifier.verify_and_save_script(job["site_id"], script_code=ad.script_code, strategy_summary=ad.strategy_summary, origin=ad.origin, manifest=ad.manifest_json, existing_adapter_id=ad.id, activate_on_pass=bool(job["payload"].get("activate_on_pass")), progress_cb=_job_progress_reporter)
    return "completed", "", res


def register_jobs() -> None:
    jobs.register("site_map", _handle_site_map)
    jobs.register("site_author", _handle_site_author)
    jobs.register("site_verify", _handle_site_verify)
    jobs.register("site_collect", _handle_site_collect)
