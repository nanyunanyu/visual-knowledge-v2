"""Celery application and queue tasks for Visual Knowledge V2."""
from __future__ import annotations

import os

from celery import Celery
from celery.signals import worker_ready

from . import service

celery = Celery("visual_knowledge_v2", broker=os.getenv("CELERY_BROKER_URL", "redis://127.0.0.1:16379/0"))
celery.conf.update(
    task_serializer="json",
    accept_content=["json"],
    task_ignore_result=True,
    worker_prefetch_multiplier=1,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    broker_connection_retry_on_startup=True,
    broker_transport_options={"visibility_timeout": 10_800},
    task_time_limit=7200,
    task_soft_time_limit=7140,
    beat_schedule={
        "v2-maintain": {
            "task": "v2.maintain",
            "schedule": 2.0,
            "options": {"queue": "maintenance", "expires": 5},
        },
        "v2-usage-report-delivery": {
            "task": "v2.dispatch_usage_reports",
            "schedule": 5.0,
            "options": {"queue": "notifications", "expires": 10},
        },
    },
)


@celery.task(name="v2.execute")
def execute(job_id: str) -> None:
    service.execute(job_id)


@celery.task(name="v2.maintain", acks_late=False, soft_time_limit=25, time_limit=30)
def maintain() -> None:
    service.maintain(lambda job_id, queue: execute.apply_async((job_id,), queue=queue, retry=False))


@worker_ready.connect
def _check_sandbox_on_ready(sender=None, **_kwargs) -> None:
    try:
        from ..collection.sandbox_client import check_health, sandbox_url

        if sandbox_url():
            check_health()
    except Exception:
        pass


@celery.task(name="v2.dispatch_usage_reports", acks_late=False, soft_time_limit=90, time_limit=120)
def dispatch_usage_reports() -> None:
    from ..usage_reports.delivery import dispatch_usage_reports as dispatch

    dispatch()
