"""Collection runs and background job status routes."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from .. import jobs
from ..collection import runner
from ..db import db_session
from ..db.models import CollectionRun, CollectionRunEvent, Site
from ..errors import BusinessError

router = APIRouter(prefix="/api/v1")


class ResumePartialInput(runner.ResumePartialFilters):
    site_ids: list[str] = Field(min_length=1)


@router.post("/sites/{site_id}/map", status_code=202)
def map_site(site_id: str):
    return runner.queue_site_mapping(site_id)


class AuthorInput(BaseModel):
    fresh_start: bool = False
    resume_report_id: str = Field(default="", max_length=100)


@router.post("/sites/{site_id}/author", status_code=202)
def author_site(site_id: str, payload: AuthorInput | None = None):
    p = payload or AuthorInput()
    if p.fresh_start and p.resume_report_id:
        raise BusinessError(422, "从头编写时不能指定续编报告")
    return runner.queue_site_authoring(site_id, resume_report_id=p.resume_report_id, fresh_start=p.fresh_start)


@router.post("/sites/{site_id}/author/{job_id}/collect-after", status_code=202)
def collect_after(site_id: str, job_id: str, payload: runner.CollectSiteInput):
    return runner.collect_after(site_id, job_id, payload)


@router.post("/sites/{site_id}/collect", status_code=202)
def collect_site(site_id: str, payload: runner.CollectSiteInput | None = None):
    p = payload or runner.CollectSiteInput()
    return runner.queue_site_collection(
        site_id,
        trigger_kind=p.trigger_kind,
        target_images=p.target_images,
        max_pages=p.max_pages,
        scope_ids=p.scope_ids,
    )


@router.get("/sites/resume-partial/preview")
def preview_resume_partial(filters: runner.ResumePartialFilters = Depends()):
    site_ids = runner.preview_partial_sites(filters)
    return {"site_ids": site_ids, "count": len(site_ids)}


@router.post("/sites/resume-partial", status_code=202)
def resume_all_partial(payload: ResumePartialInput | None = None):
    filters = payload if payload is not None else runner.ResumePartialFilters()
    site_ids = payload.site_ids if payload is not None else runner.preview_partial_sites(filters)
    return runner.resume_partial_sites(filters, site_ids)


@router.get("/runs")
def list_runs(site_id: str = "", limit: int = Query(50, ge=1, le=200)):
    with db_session() as db:
        stmt = select(CollectionRun, Site.name).join(Site, Site.id == CollectionRun.site_id)
        if site_id:
            stmt = stmt.where(CollectionRun.site_id == site_id)
        rows = db.execute(stmt.order_by(CollectionRun.created_at.desc()).limit(limit)).all()
        return {
            "items": [
                {
                    "id": r.id,
                    "site_id": r.site_id,
                    "site_name": sname,
                    "trigger_kind": r.trigger_kind,
                    "status": r.status,
                    "pages_scanned": r.pages_scanned,
                    "items_discovered": r.items_discovered,
                    "items_ingested": r.items_ingested,
                    "items_deduped": r.items_deduped,
                    "summary": r.summary,
                    "error": r.error,
                    "created_at": r.created_at.isoformat(),
                    "finished_at": r.finished_at.isoformat() if r.finished_at else None,
                }
                for r, sname in rows
            ]
        }


@router.get("/runs/{run_id}")
def get_run(run_id: str):
    with db_session() as db:
        r = db.get(CollectionRun, run_id)
        if not r:
            raise BusinessError(404, "采集运行记录不存在")
        events = db.scalars(
            select(CollectionRunEvent).where(CollectionRunEvent.run_id == run_id).order_by(CollectionRunEvent.id.desc()).limit(200)
        ).all()
        return {
            "id": r.id,
            "site_id": r.site_id,
            "adapter_id": r.adapter_id,
            "trigger_kind": r.trigger_kind,
            "status": r.status,
            "target_images": r.target_images,
            "pages_scanned": r.pages_scanned,
            "items_discovered": r.items_discovered,
            "items_ingested": r.items_ingested,
            "items_deduped": r.items_deduped,
            "items_filtered_quality": r.items_filtered_quality,
            "items_filtered_vision": r.items_filtered_vision,
            "items_failed": r.items_failed,
            "bytes_downloaded": r.bytes_downloaded,
            "summary": r.summary,
            "error": r.error,
            "created_at": r.created_at.isoformat(),
            "started_at": r.started_at.isoformat() if r.started_at else None,
            "finished_at": r.finished_at.isoformat() if r.finished_at else None,
            "events": [
                {"id": e.id, "scope_id": e.scope_id, "stage": e.stage, "status": e.status, "detail": e.detail, "created_at": e.created_at.isoformat()}
                for e in events
            ],
        }


@router.post("/runs/{run_id}/cancel")
def cancel_run(run_id: str):
    return runner.cancel_run(run_id)


@router.get("/jobs")
def list_jobs(site_id: str | None = None, run_id: str | None = None, asset_id: str | None = None, kind: str | None = None, limit: int = 50, offset: int = 0):
    return jobs.list_jobs(site_id=site_id, run_id=run_id, asset_id=asset_id, kind=kind, limit=limit, offset=offset)


@router.get("/jobs/{job_id}")
def get_job(job_id: str):
    j = jobs.get(job_id)
    if not j:
        raise BusinessError(404, "任务不存在")
    return j


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    return runner.cancel_site_job(job_id)
