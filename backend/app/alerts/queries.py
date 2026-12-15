"""Read production snapshots; no thresholds, lifecycle changes or delivery."""
from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..db.models import Asset, CollectionRun, ModelUsage, Site
from .contracts import SiteProductionSnapshot

TOKEN_ALERT_USAGE_STAGES = ("recognition", "generation", "audit_fix")


def production_snapshots(db: Session, *, now: datetime) -> list[SiteProductionSnapshot]:
    latest_assets = (
        select(Asset.source_site_id.label("site_id"), func.max(Asset.created_at).label("latest_asset_at"))
        .where(Asset.created_at <= now)
        .group_by(Asset.source_site_id)
        .cte("latest_assets")
    )
    active_runs = (
        select(
            CollectionRun.site_id,
            func.min(func.coalesce(CollectionRun.started_at, CollectionRun.created_at)).label("active_run_since"),
        )
        .where(CollectionRun.status.in_(("queued", "running")), CollectionRun.created_at <= now)
        .group_by(CollectionRun.site_id)
        .subquery()
    )
    usage = (
        select(
            ModelUsage.site_id,
            func.coalesce(
                func.sum(ModelUsage.input_tokens + ModelUsage.output_tokens).filter(
                    (ModelUsage.created_at >= func.coalesce(latest_assets.c.latest_asset_at, Site.created_at))
                    & (ModelUsage.stage.in_(TOKEN_ALERT_USAGE_STAGES))
                ),
                0,
            ).label("tokens_since_ingest"),
        )
        .join(Site, Site.id == ModelUsage.site_id)
        .outerjoin(latest_assets, latest_assets.c.site_id == Site.id)
        .where(Site.deleted_at.is_(None), ModelUsage.usage_known.is_(True), ModelUsage.created_at <= now)
        .group_by(ModelUsage.site_id)
        .subquery()
    )
    # Aggregate independently before joining so multiple assets, runs and calls
    # cannot multiply token totals. One query also avoids per-site round trips.
    rows = db.execute(
        select(
            Site.id,
            Site.name,
            Site.created_at,
            latest_assets.c.latest_asset_at,
            active_runs.c.active_run_since,
            func.coalesce(usage.c.tokens_since_ingest, 0).label("tokens_since_ingest"),
        )
        .outerjoin(latest_assets, latest_assets.c.site_id == Site.id)
        .outerjoin(active_runs, active_runs.c.site_id == Site.id)
        .outerjoin(usage, usage.c.site_id == Site.id)
        .where(
            Site.deleted_at.is_(None),
            or_(active_runs.c.site_id.is_not(None), usage.c.site_id.is_not(None)),
        )
    ).all()
    return [
        SiteProductionSnapshot(
            site_id=row.id,
            site_name=row.name,
            site_created_at=row.created_at,
            latest_asset_at=row.latest_asset_at,
            active_run_since=row.active_run_since,
            tokens_since_ingest=int(row.tokens_since_ingest),
        )
        for row in rows
    ]
