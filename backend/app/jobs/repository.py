"""Durable job persistence, outbox entries, and lease fencing."""
from __future__ import annotations

from contextvars import ContextVar
from datetime import timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ..db import advisory_lock, db_session
from ..db.models import Job, JobOutbox

ACTIVE = ("queued", "running")
LEASE = timedelta(seconds=90)
REPUBLISH_AFTER = timedelta(seconds=60)
current_attempt: ContextVar[tuple[str, int] | None] = ContextVar("current_attempt", default=None)


class JobConflict(Exception):
    pass


class LeaseLost(Exception):
    pass


JOB_FIELDS = (
    "id",
    "kind",
    "status",
    "queue",
    "site_id",
    "run_id",
    "asset_id",
    "discovery_id",
    "batch_id",
    "total",
    "processed",
    "error",
    "result",
    "error_code",
    "created_at",
    "updated_at",
)


def public(job: Job) -> dict[str, Any]:
    out = {name: getattr(job, name) for name in JOB_FIELDS}
    for dt_key in ("created_at", "updated_at"):
        if out[dt_key] is not None:
            out[dt_key] = out[dt_key].isoformat()
    return out


def submit(
    session: Session,
    kind: str,
    *,
    scope: str,
    site_id: str | None = None,
    run_id: str | None = None,
    asset_id: str | None = None,
    discovery_id: str | None = None,
    batch_id: str | None = None,
    job_id: str | None = None,
    total: int = 0,
    payload: dict[str, Any] | None = None,
) -> str:
    queue = "vision" if kind.startswith("vision_") else "collection"
    jid = job_id or str(uuid4())
    stmt = (
        insert(Job)
        .values(
            id=jid,
            kind=kind,
            scope=scope,
            queue=queue,
            site_id=site_id,
            run_id=run_id,
            asset_id=asset_id,
            discovery_id=discovery_id,
            batch_id=batch_id,
            payload=payload or {},
            total=total,
        )
        .on_conflict_do_nothing()
        .returning(Job.id)
    )
    inserted_id = session.execute(stmt).scalar()
    if not inserted_id:
        raise JobConflict("已有任务正在处理该资源")
    session.execute(insert(JobOutbox).values(job_id=inserted_id))
    return inserted_id


def get(job_id: str) -> dict[str, Any] | None:
    with db_session() as db:
        job = db.get(Job, job_id)
        return public(job) if job else None


def list_jobs(
    *,
    limit: int = 50,
    offset: int = 0,
    site_id: str | None = None,
    run_id: str | None = None,
    asset_id: str | None = None,
    kind: str | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    stmt = select(Job)
    if site_id is not None:
        stmt = stmt.where(Job.site_id == site_id)
    if run_id is not None:
        stmt = stmt.where(Job.run_id == run_id)
    if asset_id is not None:
        stmt = stmt.where(Job.asset_id == asset_id)
    if kind is not None:
        stmt = stmt.where(Job.kind == kind)
    if status is not None:
        stmt = stmt.where(Job.status == status)
    with db_session() as db:
        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = db.scalars(stmt.order_by(Job.created_at.desc(), Job.id).limit(limit).offset(offset)).all()
        return {"items": [public(r) for r in rows], "total": total}


def _owned(job_id: str, attempt: int):
    return (Job.id == job_id, Job.attempt == attempt, Job.status == "running", Job.lease_until > func.clock_timestamp())


def verify_lease(session: Session) -> None:
    claimed = current_attempt.get()
    if claimed and session.scalar(select(Job.id).where(*_owned(*claimed)).with_for_update(read=True)) is None:
        raise LeaseLost()


def claim(job_id: str) -> dict[str, Any] | None:
    with db_session() as db:
        job = db.scalar(
            update(Job)
            .where(Job.id == job_id, Job.status == "queued")
            .values(
                status="running",
                attempt=Job.attempt + 1,
                lease_until=func.clock_timestamp() + LEASE,
                updated_at=func.now(),
            )
            .returning(Job)
        )
        if job is None:
            return None
        return public(job) | {"attempt": job.attempt, "payload": job.payload}


def renew(job_id: str, attempt: int) -> bool:
    with db_session() as db:
        return (
            db.execute(update(Job).where(*_owned(job_id, attempt)).values(lease_until=func.clock_timestamp() + LEASE)).rowcount
            == 1
        )


def before_external_call() -> None:
    claimed = current_attempt.get()
    if claimed:
        with db_session() as db:
            if not db.execute(update(Job).where(*_owned(*claimed)).values(external_call=True)).rowcount:
                raise LeaseLost()


def progress(processed: int) -> None:
    claimed = current_attempt.get()
    if claimed:
        with db_session() as db:
            db.execute(update(Job).where(*_owned(*claimed)).values(processed=processed, updated_at=func.now()))


def report_progress(
    *,
    processed: int | None = None,
    total: int | None = None,
    stage: str = "",
    detail: str = "",
    meta: dict[str, Any] | None = None,
    check_lease: bool = False,
) -> None:
    claimed = current_attempt.get()
    if not claimed:
        return
    values: dict[str, Any] = {"updated_at": func.now()}
    if processed is not None:
        values["processed"] = max(0, int(processed))
    if total is not None:
        values["total"] = max(0, int(total))
    if stage or detail or meta:
        progress_doc: dict[str, Any] = {}
        if stage:
            progress_doc["stage"] = stage
        if detail:
            progress_doc["detail"] = detail[:500]
        if meta:
            progress_doc["meta"] = meta
        values["result"] = {"progress": progress_doc}
    with db_session() as db:
        res = db.execute(update(Job).where(*_owned(*claimed)).values(**values))
        if check_lease and res.rowcount == 0:
            raise LeaseLost()


def finish(job: dict[str, Any], *, status: str, result: dict[str, Any] | None = None, error: str = "", error_code: int | None = None) -> None:
    with db_session() as db:
        transfer = job.get("kind") == "site_author" and status == "completed"
        if transfer:
            advisory_lock(db, f"site:{job['site_id']}")
        updated = db.execute(
            update(Job)
            .where(*_owned(job["id"], job["attempt"]))
            .values(status=status, result=result, error=error, error_code=error_code, lease_until=None, updated_at=func.now())
        )
        if updated.rowcount:
            db.execute(delete(JobOutbox).where(JobOutbox.job_id == job["id"]))
            if transfer:
                # Release the unique live-job slot and commit its successor atomically.
                from ..collection.runner import handoff
                handoff(db, db.get(Job, job["id"]))


def cancel(session: Session, job_id: str, *, running: bool = False) -> bool:
    statuses = ACTIVE if running else ("queued",)
    return (
        session.execute(
            update(Job)
            .where(Job.id == job_id, Job.status.in_(statuses))
            .values(status="cancelled", lease_until=None, updated_at=func.now())
        ).rowcount
        == 1
    )
