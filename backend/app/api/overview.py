"""Production overview dashboard and readiness endpoints."""
from __future__ import annotations

from typing import Any

from datetime import datetime, timezone

from fastapi import APIRouter, Header
from sqlalchemy import func, select, text

from .. import config, constants, prompts
from ..collection import sandbox_client
from ..db import db_session
from ..db.models import Asset, AssetAnnotation, CollectionRun, ModelUsage, Site
from ..discovery import service as discovery_svc
from ..usage import acknowledge_alert, billing_settings, budget_periods, list_alerts

router = APIRouter()


@router.get("/health")
def health():
    return {"ok": True, "version": constants.APP_VERSION}


@router.get("/ready")
def ready():
    with db_session() as db:
        db.execute(text("SELECT 1"))
    return {"ok": True}


@router.get("/api/v1/me")
def me(x_forwarded_user: str | None = Header(default=None)):
    return {"username": (x_forwarded_user or "").strip()}


@router.get("/api/v1/dashboard")
def dashboard() -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    day_start, month_start, _, _ = budget_periods(now)
    billing = billing_settings()
    with db_session() as db:
        total_assets = db.scalar(select(func.count(Asset.id))) or 0
        total_sites = db.scalar(select(func.count(Site.id)).where(Site.deleted_at.is_(None))) or 0
        site_statuses = dict(
            db.execute(select(Site.collection_status, func.count()).where(Site.deleted_at.is_(None)).group_by(Site.collection_status)).all()
        )
        review_statuses = dict(
            db.execute(select(AssetAnnotation.review_status, func.count()).group_by(AssetAnnotation.review_status)).all()
        )
        audit_statuses = dict(
            db.execute(select(AssetAnnotation.audit_status, func.count()).group_by(AssetAnnotation.audit_status)).all()
        )
        ai_statuses = dict(
            db.execute(select(AssetAnnotation.ai_stage_state, func.count()).group_by(AssetAnnotation.ai_stage_state)).all()
        )
        exportable_assets = (
            db.scalar(
                select(func.count(Asset.id))
                .join(AssetAnnotation, AssetAnnotation.asset_id == Asset.id)
                .where(Asset.quality == "pass", AssetAnnotation.audit_status == "passed")
            )
            or 0
        )
        quality_review = db.scalar(select(func.count(Asset.id)).where(Asset.quality == "review")) or 0

        # 30-discipline coverage matrix
        subfield_counts = dict(
            db.execute(
                select(AssetAnnotation.subfield, func.count())
                .where(AssetAnnotation.review_status != "rejected")
                .group_by(AssetAnnotation.subfield)
            ).all()
        )
        approved_counts = dict(
            db.execute(
                select(AssetAnnotation.subfield, func.count())
                .where(AssetAnnotation.review_status == "approved")
                .group_by(AssetAnnotation.subfield)
            ).all()
        )
        audit_passed_counts = dict(
            db.execute(
                select(AssetAnnotation.subfield, func.count())
                .join(Asset, Asset.id == AssetAnnotation.asset_id)
                .where(AssetAnnotation.audit_status == "passed", Asset.quality == "pass")
                .group_by(AssetAnnotation.subfield)
            ).all()
        )
        matrix = []
        for cat, subjects in constants.VISION_SUBJECTS.items():
            for sub in subjects:
                matrix.append(
                    {
                        "category": cat,
                        "subject": sub,
                        "priority": sub in constants.PRIORITY_SUBJECTS,
                        "total": subfield_counts.get(sub, 0),
                        "approved": approved_counts.get(sub, 0),
                        "audit_passed": audit_passed_counts.get(sub, 0),
                    }
                )

        recent_runs = db.execute(
            select(CollectionRun, Site.name)
            .join(Site, Site.id == CollectionRun.site_id)
            .order_by(CollectionRun.created_at.desc())
            .limit(10)
        ).all()
        usage_row = db.execute(select(func.count(ModelUsage.id), func.coalesce(func.sum(ModelUsage.input_tokens + ModelUsage.output_tokens), 0))).first()
        usage_today = db.execute(
            select(
                func.count(ModelUsage.id),
                func.coalesce(func.sum(ModelUsage.input_tokens + ModelUsage.output_tokens), 0),
            ).where(ModelUsage.created_at >= day_start, ModelUsage.created_at < now)
        ).first()
        usage_month = db.execute(
            select(
                func.count(ModelUsage.id),
                func.coalesce(func.sum(ModelUsage.input_tokens + ModelUsage.output_tokens), 0),
            ).where(ModelUsage.created_at >= month_start, ModelUsage.created_at < now)
        ).first()
        cost_today = db.scalar(select(func.coalesce(func.sum(ModelUsage.cost), 0)).where(ModelUsage.created_at >= day_start, ModelUsage.created_at < now, ModelUsage.currency == billing["currency"])) or 0
        cost_month = db.scalar(select(func.coalesce(func.sum(ModelUsage.cost), 0)).where(ModelUsage.created_at >= month_start, ModelUsage.created_at < now, ModelUsage.currency == billing["currency"])) or 0
        unknown_cost_calls = db.scalar(select(func.count(ModelUsage.id)).where(ModelUsage.cost.is_(None))) or 0
        recent_model_usage = db.execute(
            select(ModelUsage, Site.name)
            .outerjoin(Site, Site.id == ModelUsage.site_id)
            .order_by(ModelUsage.created_at.desc(), ModelUsage.id.desc())
            .limit(20)
        ).all()

    return {
        "assets": total_assets,
        "sites": total_sites,
        "site_statuses": site_statuses,
        "review_statuses": review_statuses,
        "audit_statuses": audit_statuses,
        "exportable_assets": exportable_assets,
        "ai_statuses": ai_statuses,
        "quality_review": quality_review,
        "discipline_matrix": matrix,
        "recent_runs": [
            {
                "id": r.id,
                "site_id": r.site_id,
                "site_name": sname,
                "trigger_kind": r.trigger_kind,
                "status": r.status,
                "items_ingested": r.items_ingested,
                "pages_scanned": r.pages_scanned,
                "summary": r.summary,
                "created_at": r.created_at.isoformat(),
            }
            for r, sname in recent_runs
        ],
        "model_calls": int(usage_row[0]) if usage_row else 0,
        "model_tokens": int(usage_row[1]) if usage_row else 0,
        "model_calls_today": int(usage_today[0]) if usage_today else 0,
        "model_tokens_today": int(usage_today[1]) if usage_today else 0,
        "model_calls_month": int(usage_month[0]) if usage_month else 0,
        "model_tokens_month": int(usage_month[1]) if usage_month else 0,
        "model_cost_today": float(cost_today),
        "model_cost_month": float(cost_month),
        "model_currency": billing["currency"],
        "daily_budget": billing["daily_budget"],
        "monthly_budget": billing["monthly_budget"],
        "unknown_cost_calls": int(unknown_cost_calls),
        "recent_model_usage": [
            {
                "id": row.id,
                "provider": row.provider,
                "model": row.model,
                "stage": row.stage,
                "site_name": site_name or "—",
                "input_tokens": row.input_tokens,
                "output_tokens": row.output_tokens,
                "usage_known": row.usage_known,
                "cost": float(row.cost) if row.cost is not None else None,
                "currency": row.currency,
                "status": row.status,
                "created_at": row.created_at.isoformat(),
            }
            for row, site_name in recent_model_usage
        ],
        "alerts": list_alerts(limit=100),
    }


@router.post("/api/v1/alerts/{alert_id}/acknowledge")
def acknowledge_production_alert(alert_id: int):
    return acknowledge_alert(alert_id)


@router.get("/api/v1/meta")
def meta():
    return {
        "version": constants.APP_VERSION,
        "categories": constants.VISION_SUBJECTS,
        "priority_subjects": list(constants.PRIORITY_SUBJECTS),
        "site_statuses": list(constants.SITE_COLLECTION_STATUSES),
        "ai_states": list(constants.AI_STAGE_STATES),
        "agent": config.public_profile("agent"),
        "vision": config.public_profile("vision"),
        "audit": config.public_profile("audit"),
        "collector": config.collector_options(),
        "discovery": discovery_svc.discovery_config(),
        "sandbox": sandbox_client.check_health(),
        "prompts": prompts.get_prompts(),
    }
