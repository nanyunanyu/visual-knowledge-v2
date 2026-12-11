"""Pure production-rule calculations: values in, observations out."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .contracts import ProductionAlertSettings, ProductionRuleResult, SiteProductionSnapshot

_display_zone = ZoneInfo("Asia/Shanghai")


def no_ingest_rule(
    snapshot: SiteProductionSnapshot, settings: ProductionAlertSettings, *, now: datetime,
) -> ProductionRuleResult:
    idle_since = snapshot.active_run_since
    if idle_since and snapshot.latest_asset_at:
        idle_since = max(idle_since, snapshot.latest_asset_at)
    triggered = bool(
        settings.no_ingest_enabled
        and idle_since is not None
        and now - idle_since >= timedelta(hours=settings.no_ingest_hours)
    )
    since_label = idle_since.astimezone(_display_zone).strftime("%Y-%m-%d %H:%M") if idle_since else ""
    return ProductionRuleResult(
        site_id=snapshot.site_id,
        kind="no_ingest_3h",  # Stable identity for alerts created before configurable thresholds.
        triggered=triggered,
        title=f"{snapshot.site_name} 已连续 {settings.no_ingest_hours} 小时未成功入库",
        detail=f"采集任务排队或运行中，自 {since_label}（北京时间）起没有新增入库。" if idle_since else "当前没有排队或运行中的采集任务。",
    )


def token_without_ingest_rule(
    snapshot: SiteProductionSnapshot, settings: ProductionAlertSettings,
) -> ProductionRuleResult:
    anchor_label = "上次成功入库后" if snapshot.latest_asset_at else "自站点创建以来"
    return ProductionRuleResult(
        site_id=snapshot.site_id,
        kind="token_without_ingest",
        triggered=settings.token_without_ingest_enabled and snapshot.tokens_since_ingest >= settings.token_without_ingest_threshold,
        title=f"{snapshot.site_name} 消耗大量 token 但无新增数据",
        detail=f"{anchor_label}已消耗 {snapshot.tokens_since_ingest:,} tokens（阈值 {settings.token_without_ingest_threshold:,}），尚无新增入库。",
        severity="critical",
    )
