"""Site, scope, alias, and credential management services."""
from __future__ import annotations

import hashlib
import re
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field
from sqlalchemy import ColumnElement, delete, func, or_, select

from .. import config, constants
from ..db import advisory_lock, db_session, utcnow
from ..db.models import (
    AssetObservation,
    PreparationReport,
    CollectionRun,
    Job,
    Site,
    SiteAdapter,
    SiteAlias,
    SiteScope,
    SiteScopePage,
)
from ..errors import BusinessError
from . import access, url_utils

SITE_JOB_KINDS = ("site_map", "site_author", "site_verify", "site_collect")
PREP_JOB_KINDS = ("site_map", "site_author", "site_verify")


class SiteCreateInput(BaseModel):
    name: str = Field(min_length=1, max_length=300)
    entry_url: str = Field(min_length=1, max_length=4000)
    category: str = Field(default="", max_length=200)
    disciplines: list[str] = Field(default_factory=list)
    image_types: str = Field(default="", max_length=500)
    estimated_total: int = Field(default=0, ge=0, le=100_000_000)
    license: str = Field(default="", max_length=500)
    acquisition: str = Field(default="", max_length=500)
    priority: str = Field(default="", max_length=100)
    notes: str = Field(default="", max_length=4000)
    access_policy: Literal["auto", "credentials", "manual"] = "auto"
    auto_process_ai: bool = False
    schedule_enabled: bool = False
    target_subject: str = Field(default="", max_length=100)
    target_topic: str = Field(default="", max_length=200)


class SitePatchInput(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=300)
    entry_url: str | None = Field(default=None, max_length=4000)
    category: str | None = Field(default=None, max_length=200)
    disciplines: list[str] | None = None
    image_types: str | None = Field(default=None, max_length=500)
    estimated_total: int | None = Field(default=None, ge=0, le=100_000_000)
    license: str | None = Field(default=None, max_length=500)
    acquisition: str | None = Field(default=None, max_length=500)
    notes: str | None = Field(default=None, max_length=4000)
    access_policy: Literal["auto", "credentials", "manual"] | None = None
    extra_hosts: list[str] | None = None
    auto_process_ai: bool | None = None
    schedule_enabled: bool | None = None
    schedule_interval_days: int | None = Field(default=None, ge=1, le=90)
    target_subject: str | None = Field(default=None, max_length=100)
    target_topic: str | None = Field(default=None, max_length=200)
    needs_coverage_check: bool | None = None
    collection_status: Literal[
        "discovered",
        "mapped",
        "script_ready",
        "collecting",
        "partial",
        "suspect_incomplete",
        "exhausted",
        "blocked",
    ] | None = None


class SiteCredentialsInput(BaseModel):
    headers: dict[str, str] = Field(default_factory=dict)
    cookies: str = Field(default="", max_length=8000)
    clear: bool = False


class ScopeCreateInput(BaseModel):
    scope_key: str = Field(min_length=1, max_length=200)
    label: str = Field(default="", max_length=300)
    entry_url: str = Field(min_length=1, max_length=4000)
    estimated_items: int = Field(default=0, ge=0, le=100_000_000)


class ScopePatchInput(BaseModel):
    label: str | None = Field(default=None, max_length=300)
    entry_url: str | None = Field(default=None, max_length=4000)
    estimated_items: int | None = Field(default=None, ge=0, le=100_000_000)
    status: Literal["pending", "partial", "exhausted", "skipped"] | None = None
    reset_cursor: bool = False


class SiteBulkActionInput(BaseModel):
    site_ids: list[str] = Field(min_length=1, max_length=500)
    action: Literal["enable_ai", "disable_ai", "enable_schedule", "disable_schedule", "set_policy", "queue_collect", "queue_map_and_author"]
    access_policy: Literal["auto", "credentials", "manual"] | None = None
    target_images: int = Field(default=0, ge=0, le=1_000_000)


def _site_dict(site: Site) -> dict[str, Any]:
    access_reason = access.access_block_reason(site)
    return {
        "id": site.id,
        "slug": site.slug,
        "name": site.name,
        "entry_url": site.entry_url,
        "canonical_url": site.canonical_url,
        "origin_url": site.origin_url,
        "category": site.category,
        "disciplines": site.disciplines,
        "image_types": site.image_types,
        "estimated_scale": site.estimated_scale,
        "estimated_total": site.estimated_total,
        "license": site.license,
        "acquisition": site.acquisition,
        "priority": site.priority,
        "notes": site.notes,
        "access_policy": site.access_policy,
        "access_block_reason": access_reason,
        "extra_hosts": site.extra_hosts,
        "collection_status": "blocked" if access_reason else site.collection_status,
        "exhaustion_reason": site.exhaustion_reason,
        "auto_process_ai": site.auto_process_ai,
        "schedule_enabled": site.schedule_enabled,
        "schedule_interval_days": site.schedule_interval_days,
        "next_run_at": site.next_run_at.isoformat() if site.next_run_at else None,
        "last_run_at": site.last_run_at.isoformat() if site.last_run_at else None,
        "active_adapter_id": site.active_adapter_id,
        "target_subject": site.target_subject,
        "target_topic": site.target_topic,
        "discovered_count": site.discovered_count,
        "ingested_count": site.ingested_count,
        "deduped_count": site.deduped_count,
        "filtered_quality_count": site.filtered_quality_count,
        "filtered_vision_count": site.filtered_vision_count,
        "retryable_failed_count": site.retryable_failed_count,
        "last_error": site.last_error,
        "needs_coverage_check": site.needs_coverage_check,
        "created_at": site.created_at.isoformat(),
        "updated_at": site.updated_at.isoformat(),
    }


def _scope_dict(scope: SiteScope) -> dict[str, Any]:
    return {
        "id": scope.id,
        "site_id": scope.site_id,
        "scope_key": scope.scope_key,
        "label": scope.label,
        "entry_url": scope.entry_url,
        "estimated_items": scope.estimated_items,
        "discovered_items": scope.discovered_items,
        "ingested_items": scope.ingested_items,
        "status": scope.status,
        "cursor": scope.cursor,
        "pages_scanned": scope.pages_scanned,
        "retry_pages": scope.retry_pages_json,
        "last_error": scope.last_error,
        "last_run_at": scope.last_run_at.isoformat() if scope.last_run_at else None,
        "updated_at": scope.updated_at.isoformat(),
    }


def _adapter_summary(adapter: SiteAdapter | None) -> dict[str, Any] | None:
    if not adapter:
        return None
    return {
        "id": adapter.id,
        "version": adapter.version,
        "origin": adapter.origin,
        "strategy_summary": adapter.strategy_summary,
        "verification_status": adapter.verification_status,
        "verified_scopes": adapter.verified_scopes,
        "verification_report": adapter.verification_report_json,
        "enabled": adapter.enabled,
        "disabled_reason": adapter.disabled_reason,
        "created_at": adapter.created_at.isoformat(),
    }


def _run_dict(run: CollectionRun) -> dict[str, Any]:
    return {
        "id": run.id,
        "site_id": run.site_id,
        "adapter_id": run.adapter_id,
        "trigger_kind": run.trigger_kind,
        "status": run.status,
        "target_images": run.target_images,
        "pages_scanned": run.pages_scanned,
        "items_discovered": run.items_discovered,
        "items_ingested": run.items_ingested,
        "items_deduped": run.items_deduped,
        "items_filtered_quality": run.items_filtered_quality,
        "items_filtered_vision": run.items_filtered_vision,
        "items_failed": run.items_failed,
        "bytes_downloaded": run.bytes_downloaded,
        "summary": run.summary,
        "error": run.error,
        "created_at": run.created_at.isoformat(),
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
    }


def _job_summary(job: Job | None) -> dict[str, Any] | None:
    if not job:
        return None
    progress = (
        job.result.get("progress")
        if isinstance(job.result, dict) and job.status == "running" and isinstance(job.result.get("progress"), dict)
        else None
    )
    return {
        "id": job.id,
        "kind": job.kind,
        "status": job.status,
        "run_id": job.run_id,
        "total": job.total,
        "processed": job.processed,
        "progress": progress,
        "collect_requested": bool(job.payload.get("collect_after")),
        "result": {k: job.result.get(k) for k in ("activated", "verification_status", "stop_reason", "adapter_id")} if isinstance(job.result, dict) else {},
        "error": job.error,
        "created_at": job.created_at.isoformat(),
        "updated_at": job.updated_at.isoformat(),
    }


def ensure_default_scope(session, site: Site) -> SiteScope:
    existing = session.scalar(select(SiteScope).where(SiteScope.site_id == site.id).order_by(SiteScope.created_at))
    if existing:
        return existing
    url = site.canonical_url or site.entry_url
    scope = SiteScope(
        id=str(uuid4()),
        site_id=site.id,
        scope_key="default",
        label="默认入口",
        entry_url=url,
        estimated_items=site.estimated_total,
    )
    session.add(scope)
    return scope


def create_site(payload: SiteCreateInput) -> dict[str, Any]:
    try:
        norm = url_utils.normalized_url(payload.entry_url)
    except ValueError as exc:
        raise BusinessError(422, str(exc)) from exc

    with db_session() as db:
        advisory_lock(db, "sites-catalog")
        alias = db.get(SiteAlias, norm)
        if alias:
            existing = db.get(Site, alias.site_id)
            if existing and existing.deleted_at is None:
                raise BusinessError(409, f"该入口已登记在站点「{existing.name}」中")

        site_id = str(uuid4())
        disciplines = url_utils.parse_disciplines(payload.disciplines)
        target_subject = payload.target_subject or next((d for d in disciplines if d in constants.VISION_CATEGORIES), "")
        site = Site(
            id=site_id,
            slug=url_utils.make_slug(payload.name, f"{payload.name}:{norm}:{site_id}"),
            name=payload.name.strip(),
            entry_url=payload.entry_url.strip(),
            canonical_url=norm,
            category=payload.category.strip() or (constants.VISION_CATEGORIES.get(target_subject, "") if target_subject else ""),
            disciplines=disciplines,
            image_types=payload.image_types.strip(),
            estimated_total=payload.estimated_total,
            license=payload.license.strip(),
            acquisition=payload.acquisition.strip(),
            priority=payload.priority.strip(),
            notes=payload.notes.strip(),
            access_policy=payload.access_policy,
            auto_process_ai=payload.auto_process_ai,
            schedule_enabled=payload.schedule_enabled,
            target_subject=target_subject,
            target_topic=payload.target_topic.strip(),
            collection_status="discovered",
        )
        db.add(site)
        db.flush()
        db.add(SiteAlias(normalized_url=norm, site_id=site_id))
        ensure_default_scope(db, site)
        db.flush()
        return _site_dict(site)


def site_filter_conditions(
    *,
    q: str = "",
    category: str = "",
    discipline: str = "",
    needs_coverage_check: bool | None = None,
    has_adapter: bool | None = None,
) -> list[ColumnElement[bool]]:
    conditions = [Site.deleted_at.is_(None)]
    if category:
        conditions.append(Site.category == category)
    if discipline:
        conditions.append(or_(Site.target_subject == discipline, Site.disciplines.contains([discipline])))
    if needs_coverage_check is not None:
        conditions.append(Site.needs_coverage_check.is_(needs_coverage_check))
    if has_adapter is not None:
        conditions.append(Site.active_adapter_id.is_not(None) if has_adapter else Site.active_adapter_id.is_(None))
    if q.strip():
        pat = f"%{q.strip()}%"
        alias_site_ids = select(SiteAlias.site_id).where(SiteAlias.normalized_url.ilike(pat))
        conditions.append(
            or_(
                Site.name.ilike(pat),
                Site.slug.ilike(pat),
                Site.entry_url.ilike(pat),
                Site.canonical_url.ilike(pat),
                Site.image_types.ilike(pat),
                Site.id.in_(alias_site_ids),
            )
        )
    return conditions


def list_sites(
    *,
    q: str = "",
    category: str = "",
    discipline: str = "",
    status: str = "",
    needs_coverage_check: bool | None = None,
    has_adapter: bool | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    limit = min(max(limit, 1), 200)
    offset = max(offset, 0)
    conditions = site_filter_conditions(
        q=q, category=category, discipline=discipline,
        needs_coverage_check=needs_coverage_check, has_adapter=has_adapter,
    )
    collection_status = access.effective_collection_status()
    stmt = select(Site).where(*conditions)
    if status:
        stmt = stmt.where(collection_status == status)

    with db_session() as db:
        sites = db.scalars(stmt.order_by(Site.updated_at.desc(), Site.name, Site.id).limit(limit).offset(offset)).all()
        site_ids = [s.id for s in sites]
        categories = list(
            db.scalars(select(Site.category).where(Site.deleted_at.is_(None), Site.category != "").distinct().order_by(Site.category)).all()
        )
        count_by_status = select(collection_status, func.count()).group_by(collection_status)
        status_counts = dict(db.execute(count_by_status.where(Site.deleted_at.is_(None))).all())
        filter_status_counts = (
            dict(db.execute(count_by_status.where(*conditions)).all()) if len(conditions) > 1 else status_counts
        )
        total = filter_status_counts.get(status, 0) if status else sum(filter_status_counts.values())

        adapter_map: dict[str, SiteAdapter] = {}
        scope_stats: dict[str, dict[str, int]] = {}
        active_runs: dict[str, CollectionRun] = {}
        latest_runs: dict[str, CollectionRun] = {}
        active_jobs: dict[str, Job] = {}
        latest_prep_jobs: dict[str, Job] = {}

        if site_ids:
            adapter_ids = [s.active_adapter_id for s in sites if s.active_adapter_id]
            if adapter_ids:
                for ad in db.scalars(select(SiteAdapter).where(SiteAdapter.id.in_(adapter_ids))).all():
                    adapter_map[ad.id] = ad

            for sid, sc_status, cnt in db.execute(
                select(SiteScope.site_id, SiteScope.status, func.count()).where(SiteScope.site_id.in_(site_ids)).group_by(SiteScope.site_id, SiteScope.status)
            ).all():
                bucket = scope_stats.setdefault(sid, {"total": 0, "exhausted": 0, "partial": 0, "pending": 0, "failed": 0})
                bucket["total"] += cnt
                if sc_status in bucket:
                    bucket[sc_status] += cnt

            for run in db.scalars(
                select(CollectionRun).where(CollectionRun.site_id.in_(site_ids)).order_by(CollectionRun.created_at.desc())
            ).all():
                if run.status in {"queued", "running"} and run.site_id not in active_runs:
                    active_runs[run.site_id] = run
                if run.site_id not in latest_runs:
                    latest_runs[run.site_id] = run

            for job in db.scalars(
                select(Job)
                .where(Job.site_id.in_(site_ids), Job.kind.in_(SITE_JOB_KINDS), Job.status.in_(("queued", "running")))
                .order_by(Job.created_at.desc(), Job.id.desc())
            ).all():
                if job.site_id and job.site_id not in active_jobs:
                    active_jobs[job.site_id] = job

            for job in db.scalars(
                select(Job)
                .where(Job.site_id.in_(site_ids), Job.kind.in_(PREP_JOB_KINDS))
                .distinct(Job.site_id)
                .order_by(Job.site_id, Job.created_at.desc(), Job.id.desc())
            ).all():
                if job.site_id:
                    latest_prep_jobs[job.site_id] = job

        items = []
        for s in sites:
            d = _site_dict(s)
            d["active_adapter"] = _adapter_summary(adapter_map.get(s.active_adapter_id or ""))
            d["scope_stats"] = scope_stats.get(s.id, {"total": 0, "exhausted": 0, "partial": 0, "pending": 0, "failed": 0})
            d["active_run"] = _run_dict(active_runs[s.id]) if s.id in active_runs else None
            d["latest_run"] = _run_dict(latest_runs[s.id]) if s.id in latest_runs else None
            d["active_job"] = _job_summary(active_jobs.get(s.id))
            d["latest_prep_job"] = _job_summary(latest_prep_jobs.get(s.id))
            items.append(d)

        return {
            "items": items, "total": total, "categories": categories,
            "status_counts": status_counts, "filter_status_counts": filter_status_counts,
        }


def get_site_detail(site_id: str) -> dict[str, Any]:
    with db_session() as db:
        site = db.get(Site, site_id)
        if not site or site.deleted_at is not None:
            raise BusinessError(404, "站点不存在")
        scopes = db.scalars(select(SiteScope).where(SiteScope.site_id == site_id).order_by(SiteScope.created_at, SiteScope.scope_key)).all()
        adapters = db.scalars(select(SiteAdapter).where(SiteAdapter.site_id == site_id).order_by(SiteAdapter.version.desc())).all()
        runs = db.scalars(select(CollectionRun).where(CollectionRun.site_id == site_id).order_by(CollectionRun.created_at.desc()).limit(30)).all()
        active_job = db.scalar(
            select(Job)
            .where(Job.site_id == site_id, Job.kind.in_(SITE_JOB_KINDS), Job.status.in_(("queued", "running")))
            .order_by(Job.created_at.desc(), Job.id.desc())
            .limit(1)
        )
        prep_jobs = db.scalars(
            select(Job)
            .where(Job.site_id == site_id, Job.kind.in_(PREP_JOB_KINDS))
            .order_by(Job.created_at.desc(), Job.id.desc())
            .limit(20)
        ).all()
        observations = dict(
            db.execute(select(AssetObservation.outcome, func.count()).where(AssetObservation.site_id == site_id).group_by(AssetObservation.outcome)).all()
        )
        creds = config.site_credentials(site_id)
        data = _site_dict(site)
        data["credentials_configured"] = bool(creds.get("headers") or creds.get("cookies"))
        data["scopes"] = [_scope_dict(sc) for sc in scopes]
        data["adapters"] = [
            {
                **_adapter_summary(ad),
                "script_code": ad.script_code,
                "script_sha256": ad.script_sha256,
                "manifest": ad.manifest_json,
            }
            for ad in adapters
        ]
        data["runs"] = [_run_dict(r) for r in runs]
        data["active_job"] = _job_summary(active_job)
        data["latest_prep_job"] = _job_summary(prep_jobs[0]) if prep_jobs else None
        report = db.scalar(select(PreparationReport).where(PreparationReport.site_id == site_id)
                           .order_by(PreparationReport.created_at.desc()).limit(1))
        if report:
            data["latest_report"] = {"id": report.id, "job_id": report.job_id, "adapter_id": report.adapter_id,
                "status": report.status, **{k: report.data.get(k) for k in ("phase", "budget", "trial_results", "stop_reason", "first_trial", "batch", "reused_scopes", "resume_report_id", "stage_usage", "config")}}
        data["prep_jobs"] = [_job_summary(j) for j in prep_jobs]
        data["observation_counts"] = observations
        return data


def patch_site(site_id: str, payload: SitePatchInput) -> dict[str, Any]:
    with db_session() as db:
        advisory_lock(db, f"site:{site_id}")
        site = db.get(Site, site_id)
        if not site or site.deleted_at is not None:
            raise BusinessError(404, "站点不存在")

        updates = payload.model_dump(exclude_unset=True)
        if "entry_url" in updates and updates["entry_url"]:
            try:
                norm = url_utils.normalized_url(updates["entry_url"])
            except ValueError as exc:
                raise BusinessError(422, str(exc)) from exc
            site.entry_url = updates.pop("entry_url").strip()
            site.canonical_url = norm
            if not db.get(SiteAlias, norm):
                db.add(SiteAlias(normalized_url=norm, site_id=site_id))

        if "extra_hosts" in updates and updates["extra_hosts"] is not None:
            cleaned_hosts = []
            for h in updates.pop("extra_hosts"):
                val = str(h).strip().lower().rstrip(".")
                if val and re.fullmatch(r"[a-z0-9.-]+", val):
                    cleaned_hosts.append(val)
            site.extra_hosts = list(dict.fromkeys(cleaned_hosts))

        for k, v in updates.items():
            setattr(site, k, v)
        site.updated_at = utcnow()
        return _site_dict(site)


def delete_site(site_id: str) -> dict[str, Any]:
    with db_session() as db:
        advisory_lock(db, f"site:{site_id}")
        site = db.get(Site, site_id)
        if not site or site.deleted_at is not None:
            raise BusinessError(404, "站点不存在")
        active = db.scalar(select(CollectionRun.id).where(CollectionRun.site_id == site_id, CollectionRun.status.in_(("queued", "running"))))
        if active:
            raise BusinessError(409, "站点存在运行中的采集任务，请先取消")
        site.deleted_at = utcnow()
        site.schedule_enabled = False
        return {"ok": True}


def save_credentials(site_id: str, payload: SiteCredentialsInput) -> dict[str, Any]:
    with db_session() as db:
        site = db.get(Site, site_id)
        if not site or site.deleted_at is not None:
            raise BusinessError(404, "站点不存在")
    configured = config.save_site_credentials(site_id, payload.headers, payload.cookies, clear=payload.clear)
    return {"configured": configured}


def add_scope(site_id: str, payload: ScopeCreateInput) -> dict[str, Any]:
    try:
        norm = url_utils.normalized_url(payload.entry_url, strip_tracking=False)
    except ValueError as exc:
        raise BusinessError(422, str(exc)) from exc
    with db_session() as db:
        advisory_lock(db, f"site:{site_id}")
        site = db.get(Site, site_id)
        if not site or site.deleted_at is not None:
            raise BusinessError(404, "站点不存在")
        dup = db.scalar(select(SiteScope).where(SiteScope.site_id == site_id, SiteScope.scope_key == payload.scope_key.strip()))
        if dup:
            raise BusinessError(409, "该 Scope 标识已存在")
        scope = SiteScope(
            id=str(uuid4()),
            site_id=site_id,
            scope_key=payload.scope_key.strip(),
            label=payload.label.strip() or payload.scope_key.strip(),
            entry_url=norm,
            estimated_items=payload.estimated_items,
            status="pending",
        )
        db.add(scope)
        if site.collection_status == "exhausted":
            site.collection_status = "partial"
            site.exhaustion_reason = "added_new_scope"
        db.flush()
        return _scope_dict(scope)


def patch_scope(site_id: str, scope_id: str, payload: ScopePatchInput) -> dict[str, Any]:
    with db_session() as db:
        advisory_lock(db, f"site:{site_id}")
        scope = db.get(SiteScope, scope_id)
        if not scope or scope.site_id != site_id:
            raise BusinessError(404, "采集域 Scope 不存在")
        if payload.label is not None:
            scope.label = payload.label.strip()
        if payload.entry_url is not None:
            try:
                scope.entry_url = url_utils.normalized_url(payload.entry_url, strip_tracking=False)
            except ValueError as exc:
                raise BusinessError(422, str(exc)) from exc
        if payload.estimated_items is not None:
            scope.estimated_items = payload.estimated_items
        if payload.reset_cursor:
            scope.cursor = ""
            scope.retry_pages_json = []
            scope.status = "pending"
            scope.last_error = ""
            db.execute(delete(SiteScopePage).where(SiteScopePage.scope_id == scope_id))
        elif payload.status is not None:
            scope.status = payload.status
        scope.updated_at = utcnow()
        return _scope_dict(scope)


def delete_scope(site_id: str, scope_id: str) -> dict[str, Any]:
    with db_session() as db:
        advisory_lock(db, f"site:{site_id}")
        scope = db.get(SiteScope, scope_id)
        if not scope or scope.site_id != site_id:
            raise BusinessError(404, "采集域 Scope 不存在")
        db.delete(scope)
        return {"ok": True}
