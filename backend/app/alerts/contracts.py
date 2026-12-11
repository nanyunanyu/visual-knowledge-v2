"""Production-rule configuration and values, with no infrastructure dependencies."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ProductionRuleKind = Literal["no_ingest_3h", "token_without_ingest"]
PRODUCTION_RULE_KINDS: tuple[ProductionRuleKind, ...] = ("no_ingest_3h", "token_without_ingest")


class ProductionAlertSettings(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    no_ingest_enabled: bool = True
    no_ingest_hours: int = Field(default=3, ge=1, le=720)
    token_without_ingest_enabled: bool = True
    token_without_ingest_threshold: int = Field(default=500_000, ge=1, le=1_000_000_000_000)


@dataclass(frozen=True)
class SiteProductionSnapshot:
    site_id: str
    site_name: str
    site_created_at: datetime
    latest_asset_at: datetime | None
    active_run_since: datetime | None
    tokens_since_ingest: int


@dataclass(frozen=True)
class ProductionRuleResult:
    site_id: str
    kind: ProductionRuleKind
    triggered: bool
    title: str
    detail: str
    severity: Literal["warning", "critical"] = "warning"

    @property
    def fingerprint(self) -> str:
        return f"site:{self.site_id}:{self.kind}"
