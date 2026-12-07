"""Task dispatch, lease heartbeat, stale job recovery, and scheduled site runs."""
from __future__ import annotations

import logging
from threading import Event, Thread
from time import monotonic, sleep
from typing import Any, Callable

from sqlalchemy import delete, func, select, update

from .. import config
from ..db import advisory_lock, db_session, utcnow
from ..db.models import AiBatchJob, AssetAnnotation, CollectionRun, DiscoveryJob, Job, JobOutbox, Site
from ..errors import BusinessError
from . import repository

logger = logging.getLogger(__name__)
_handlers: dict[str, Callable[[dict[str, Any]], tuple[str, str, dict[str, Any] | None]]] = {}
_handlers_ready = False


def register(kind: str, handler: Callable[[dict[str, Any]], tuple[str, str, dict[str, Any] | None]]) -> None:
    _handlers[kind] = handler


def _ensure_handlers() -> None:
    global _handlers_ready
    if _handlers_ready:
        return
    from ..collection.runner import register_jobs as register_collection
    from ..discovery.service import register_jobs as register_discovery
    from ..sites.imports import register_jobs as register_imports
    from ..vision.service import register_jobs as register_vision

    register_collection()
    register_discovery()
    register_imports()
    register_vision()
    _handlers_ready = True


def _dispatch(job: dict[str, Any]):
    _ensure_handlers()
    handler = _handlers.get(job["kind"])
    if handler is None:
        raise ValueError(f"Unknown job kind: {job['kind']}")
    return handler(job)


def _keep_lease(stop: Event, job: dict[str, Any]) -> None:
    while not stop.wait(15):
        try:
            if not repository.renew(job["id"], job["attempt"]):
                return
        except Exception:
            logger.exception("Could not renew lease for job %s", job["id"])


def execute(job_id: str, *, heartbeat: bool = True) -> None:
    job = repository.claim(job_id)
    if not job:
        return
    logger.info("Executing job %s (%s)", job_id, job["kind"])
    stop = Event()
    thread = Thread(target=_keep_lease, args=(stop, job), daemon=True) if heartbeat else None
    if thread:
        thread.start()
    token = repository.current_attempt.set((job_id, job["attempt"]))
    try:
        status, error, result = _dispatch(job)
        repository.finish(job, status=status, result=result, error=error)
    except repository.LeaseLost:
        logger.info("Lease lost for job %s", job_id)
    except Exception as exc:
        code = getattr(exc, "status_code", 500)
        raw = str(exc.detail) if isinstance(exc, BusinessError) else f"{type(exc).__name__}: {exc}"
        msg = config.redact_secrets(raw)[:1000]
        logger.warning("Job %s failed (%s): %s", job_id, type(exc).__name__, msg)
        _reconcile(job, msg, error_code=code)
    finally:
        repository.current_attempt.reset(token)
        stop.set()
        if thread:
            thread.join(timeout=1)


def _reconcile(job: dict[str, Any], message: str, *, expired: bool = False, error_code: int | None = None) -> None:
    kind = job["kind"]
    job_id = job["id"]
    with db_session() as db:
        keys = [f"job:{job_id}"]
        if job.get("site_id"):
            keys.append(f"site:{job['site_id']}")
        if job.get("asset_id"):
            keys.append(f"asset:{job['asset_id']}")
        advisory_lock(db, *keys)

        clock = func.clock_timestamp()
        lease_cond = Job.lease_until <= clock if expired else Job.lease_until > clock
        row = db.execute(
            select(Job.external_call).where(Job.id == job_id, Job.attempt == job["attempt"], Job.status == "running", lease_cond).with_for_update()
        ).first()
        if row is None:
            return

        resumable = bool(expired and not row.external_call and kind in {"site_collect", "discovery_run"})
        if resumable:
            if job.get("run_id"):
                db.execute(update(CollectionRun).where(CollectionRun.id == job["run_id"], CollectionRun.status == "running").values(status="queued"))
            if job.get("discovery_id"):
                db.execute(update(DiscoveryJob).where(DiscoveryJob.id == job["discovery_id"], DiscoveryJob.state == "running").values(state="queued"))
            db.execute(update(JobOutbox).where(JobOutbox.job_id == job_id).values(publish_after=clock))
        else:
            if kind.startswith("vision_"):
                db.execute(
                    update(AssetAnnotation)
                    .where(AssetAnnotation.active_job_id == job_id)
                    .values(active_job_id=None, ai_stage_state="failed", ai_error=message)
                )
                if kind == "vision_batch" and job.get("payload", {}).get("ai_batch_id"):
                    db.execute(
                        update(AiBatchJob)
                        .where(AiBatchJob.id == job["payload"]["ai_batch_id"], AiBatchJob.status == "running")
                        .values(status="failed", error=message, updated_at=utcnow())
                    )
            if job.get("run_id"):
                run = db.get(CollectionRun, job["run_id"])
                if run and run.status in {"queued", "running"}:
                    run.status = "failed"
                    run.error = message
                    run.finished_at = utcnow()
            if job.get("site_id") and kind in {"site_map", "site_author", "site_collect"}:
                site = db.get(Site, job["site_id"])
                if site and site.collection_status == "collecting":
                    site.collection_status = "partial" if any([site.ingested_count, site.discovered_count]) else "blocked"
                    site.last_error = message
            if job.get("discovery_id"):
                db.execute(
                    update(DiscoveryJob)
                    .where(DiscoveryJob.id == job["discovery_id"], DiscoveryJob.state.in_(["queued", "running"]))
                    .values(state="failed", error=message, updated_at=utcnow())
                )
            db.execute(delete(JobOutbox).where(JobOutbox.job_id == job_id))

        db.execute(
            update(Job)
            .where(Job.id == job_id, Job.attempt == job["attempt"])
            .values(
                status="queued" if resumable else "failed",
                error="" if resumable else message,
                error_code=error_code,
                lease_until=None,
                updated_at=clock,
            )
        )


def _recover_expired() -> None:
    with db_session() as db:
        rows = db.scalars(
            select(Job).where(Job.status == "running", Job.lease_until <= func.clock_timestamp()).order_by(Job.lease_until).limit(25)
        ).all()
        expired = [repository.public(j) | {"attempt": j.attempt, "payload": j.payload} for j in rows]
    for job in expired:
        _reconcile(job, "Worker 心跳超时，任务中断", expired=True)


def _publish_outbox(dispatch_fn: Callable[[str, str], None]) -> None:
    with db_session() as db:
        entries = db.execute(
            select(JobOutbox.job_id, Job.queue)
            .join(Job, Job.id == JobOutbox.job_id)
            .where(Job.status == "queued", JobOutbox.publish_after <= func.clock_timestamp())
            .order_by(JobOutbox.publish_after, Job.created_at)
            .limit(32)
            .with_for_update(of=JobOutbox, skip_locked=True)
        ).all()
        if not entries:
            return
        ids = [row.job_id for row in entries]
        db.execute(
            update(JobOutbox)
            .where(JobOutbox.job_id.in_(ids))
            .values(publish_after=func.clock_timestamp() + repository.REPUBLISH_AFTER)
        )
    for job_id, queue in entries:
        try:
            dispatch_fn(job_id, queue)
        except Exception:
            logger.exception("Failed to dispatch outbox job %s", job_id)


def _enqueue_due_sites() -> None:
    from ..collection.runner import enqueue_due_scheduled_site

    enqueue_due_scheduled_site()


def maintain(dispatch_fn: Callable[[str, str], None]) -> None:
    _recover_expired()
    _enqueue_due_sites()
    _publish_outbox(dispatch_fn)


def wait_for_job(job_id: str, timeout: int = 180) -> Any:
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        job = repository.get(job_id)
        if not job:
            raise BusinessError(404, "任务不存在")
        if job["status"] == "completed":
            return job["result"]
        if job["status"] == "failed":
            raise BusinessError(job["error_code"] or 502, job["error"] or "任务失败")
        if job["status"] == "cancelled":
            raise BusinessError(409, "任务已取消")
        sleep(0.25)
    raise BusinessError(504, "任务执行超时，请稍后刷新状态")
