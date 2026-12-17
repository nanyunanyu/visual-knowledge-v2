"""SQLAlchemy 2.0 ORM models for Visual Knowledge V2."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class AppSetting(Base):
    __tablename__ = "app_settings"
    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)


class Project(Base):
    __tablename__ = "projects"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class Site(Base):
    __tablename__ = "sites"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    slug: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    entry_url: Mapped[str] = mapped_column(Text, default="", nullable=False)
    canonical_url: Mapped[str] = mapped_column(Text, default="", nullable=False)
    origin_url: Mapped[str] = mapped_column(Text, default="", nullable=False)
    category: Mapped[str] = mapped_column(Text, default="", nullable=False)
    disciplines: Mapped[list[str]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"), nullable=False)
    image_types: Mapped[str] = mapped_column(Text, default="", nullable=False)
    estimated_scale: Mapped[str] = mapped_column(Text, default="", nullable=False)
    estimated_total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    license: Mapped[str] = mapped_column(Text, default="", nullable=False)
    acquisition: Mapped[str] = mapped_column(Text, default="", nullable=False)
    priority: Mapped[str] = mapped_column(Text, default="", nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    access_policy: Mapped[str] = mapped_column(Text, default="auto", nullable=False)
    access_block_reason: Mapped[str] = mapped_column(Text, default="", server_default=text("''"), nullable=False)
    extra_hosts: Mapped[list[str]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"), nullable=False)
    collection_status: Mapped[str] = mapped_column(Text, default="discovered", nullable=False)
    exhaustion_reason: Mapped[str] = mapped_column(Text, default="", nullable=False)
    auto_process_ai: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    schedule_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    schedule_interval_days: Mapped[int] = mapped_column(Integer, default=7, nullable=False)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    active_adapter_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    target_subject: Mapped[str] = mapped_column(Text, default="", nullable=False)
    target_topic: Mapped[str] = mapped_column(Text, default="", nullable=False)
    discovered_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    ingested_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    deduped_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    filtered_quality_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    filtered_vision_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    retryable_failed_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error: Mapped[str] = mapped_column(Text, default="", nullable=False)
    needs_coverage_check: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class SiteAlias(Base):
    __tablename__ = "site_aliases"
    normalized_url: Mapped[str] = mapped_column(Text, primary_key=True)
    site_id: Mapped[str] = mapped_column(Text, ForeignKey("sites.id", ondelete="CASCADE"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class SiteScope(Base):
    __tablename__ = "site_scopes"
    __table_args__ = (UniqueConstraint("site_id", "scope_key", name="uq_site_scope_key"),)
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    site_id: Mapped[str] = mapped_column(Text, ForeignKey("sites.id", ondelete="CASCADE"), nullable=False)
    scope_key: Mapped[str] = mapped_column(Text, nullable=False)
    label: Mapped[str] = mapped_column(Text, default="", nullable=False)
    entry_url: Mapped[str] = mapped_column(Text, nullable=False)
    estimated_items: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    discovered_items: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    ingested_items: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[str] = mapped_column(Text, default="pending", nullable=False)
    cursor: Mapped[str] = mapped_column(Text, default="", nullable=False)
    pages_scanned: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    retry_pages_json: Mapped[list[str]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"), nullable=False)
    last_error: Mapped[str] = mapped_column(Text, default="", nullable=False)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class SiteScopePage(Base):
    __tablename__ = "site_scope_pages"
    scope_id: Mapped[str] = mapped_column(Text, ForeignKey("site_scopes.id", ondelete="CASCADE"), primary_key=True)
    url: Mapped[str] = mapped_column(Text, primary_key=True)


class SiteAdapter(Base):
    verified_scopes: Mapped[dict[str, str] | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    __tablename__ = "site_adapters"
    __table_args__ = (UniqueConstraint("site_id", "version", name="uq_site_adapter_version"),)
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    site_id: Mapped[str] = mapped_column(Text, ForeignKey("sites.id", ondelete="CASCADE"), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    origin: Mapped[str] = mapped_column(Text, default="agent_generated", nullable=False)
    manifest_json: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"), nullable=False)
    script_code: Mapped[str] = mapped_column(Text, default="", nullable=False)
    script_sha256: Mapped[str] = mapped_column(Text, default="", nullable=False)
    strategy_summary: Mapped[str] = mapped_column(Text, default="", nullable=False)
    verification_status: Mapped[str] = mapped_column(Text, default="draft", nullable=False)
    verification_policy_version: Mapped[int] = mapped_column(Integer, default=2, server_default="2", nullable=False)
    verification_report_json: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    disabled_reason: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class PreparationReport(Base):
    resume_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"), nullable=False)
    __tablename__ = "preparation_reports"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    site_id: Mapped[str] = mapped_column(Text, ForeignKey("sites.id", ondelete="CASCADE"), index=True, nullable=False)
    job_id: Mapped[str] = mapped_column(Text, default="", nullable=False)
    adapter_id: Mapped[str | None] = mapped_column(Text, ForeignKey("site_adapters.id", ondelete="SET NULL"), nullable=True)
    status: Mapped[str] = mapped_column(Text, default="running", nullable=False)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class CollectionRun(Base):
    __tablename__ = "collection_runs"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    site_id: Mapped[str] = mapped_column(Text, ForeignKey("sites.id", ondelete="CASCADE"), nullable=False)
    adapter_id: Mapped[str | None] = mapped_column(Text, ForeignKey("site_adapters.id", ondelete="SET NULL"), nullable=True)
    trigger_kind: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, default="queued", nullable=False)
    target_images: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    pages_scanned: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    items_discovered: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    items_ingested: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    items_deduped: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    items_filtered_quality: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    items_filtered_vision: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    items_failed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    bytes_downloaded: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    summary: Mapped[str] = mapped_column(Text, default="", nullable=False)
    error: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CollectionRunEvent(Base):
    __tablename__ = "collection_run_events"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(Text, ForeignKey("collection_runs.id", ondelete="CASCADE"), nullable=False)
    scope_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    stage: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    detail: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class SiteSeenItem(Base):
    __tablename__ = "site_seen_items"
    site_id: Mapped[str] = mapped_column(Text, ForeignKey("sites.id", ondelete="CASCADE"), primary_key=True)
    item_key: Mapped[str] = mapped_column(Text, primary_key=True)


class DeliveryBatch(Base):
    __tablename__ = "delivery_batches"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    project_id: Mapped[str] = mapped_column(Text, ForeignKey("projects.id"), default="ungrouped", nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, default="delivery", nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class Asset(Base):
    capture: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"), nullable=False)
    __tablename__ = "assets"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    storage_backend: Mapped[str] = mapped_column(Text, default="local", nullable=False)
    storage_key: Mapped[str] = mapped_column(Text, nullable=False)
    image_position: Mapped[int | None] = mapped_column(BigInteger, unique=True, nullable=True)
    original_filename: Mapped[str] = mapped_column(Text, nullable=False)
    mime_type: Mapped[str] = mapped_column(Text, default="image/jpeg", nullable=False)
    sha256: Mapped[str] = mapped_column(Text, default="", nullable=False)
    pixel_sha256: Mapped[str] = mapped_column(Text, default="", nullable=False)
    width: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    height: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    byte_size: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    quality: Mapped[str] = mapped_column(Text, default="pass", nullable=False)
    quality_note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    source_site_id: Mapped[str | None] = mapped_column(Text, ForeignKey("sites.id", ondelete="SET NULL"), nullable=True)
    source_scope_id: Mapped[str | None] = mapped_column(Text, ForeignKey("site_scopes.id", ondelete="SET NULL"), nullable=True)
    source_run_id: Mapped[str | None] = mapped_column(Text, ForeignKey("collection_runs.id", ondelete="SET NULL"), nullable=True)
    delivery_batch_id: Mapped[str | None] = mapped_column(Text, ForeignKey("delivery_batches.id", ondelete="SET NULL"), nullable=True)
    source_url: Mapped[str] = mapped_column(Text, default="", nullable=False)
    page_url: Mapped[str] = mapped_column(Text, default="", nullable=False)
    source_name: Mapped[str] = mapped_column(Text, default="", nullable=False)
    license: Mapped[str] = mapped_column(Text, default="", nullable=False)
    attribution: Mapped[str] = mapped_column(Text, default="", nullable=False)
    usage_scope: Mapped[str] = mapped_column(Text, default="internal_research", nullable=False)
    license_verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    raw_title: Mapped[str] = mapped_column(Text, default="", nullable=False)
    raw_description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class AssetSourceContext(Base):
    __tablename__ = "asset_source_contexts"
    asset_id: Mapped[str] = mapped_column(Text, ForeignKey("assets.id", ondelete="CASCADE"), primary_key=True)
    raw_description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    source_kind: Mapped[str] = mapped_column(Text, default="unknown", nullable=False)
    source_url: Mapped[str] = mapped_column(Text, default="", nullable=False)
    match_method: Mapped[str] = mapped_column(Text, default="unknown", nullable=False)
    confidence: Mapped[str] = mapped_column(Text, default="low", nullable=False)
    status: Mapped[str] = mapped_column(Text, default="unassessed", nullable=False)
    reason: Mapped[str] = mapped_column(Text, default="", nullable=False)
    prompt_injected: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    last_prompt_injected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    evaluated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class AssetHash(Base):
    __tablename__ = "asset_hashes"
    sha256: Mapped[str] = mapped_column(Text, primary_key=True)
    pixel_sha256: Mapped[str] = mapped_column(Text, default="", nullable=False)
    first_asset_id: Mapped[str] = mapped_column(Text, ForeignKey("assets.id", ondelete="CASCADE"), nullable=False)
    first_site_id: Mapped[str] = mapped_column(Text, default="", nullable=False)
    first_source_url: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class AssetObservation(Base):
    __tablename__ = "asset_observations"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    site_id: Mapped[str] = mapped_column(Text, default="", nullable=False)
    run_id: Mapped[str] = mapped_column(Text, default="", nullable=False)
    sha256: Mapped[str] = mapped_column(Text, default="", nullable=False)
    image_url: Mapped[str] = mapped_column(Text, default="", nullable=False)
    outcome: Mapped[str] = mapped_column(Text, nullable=False)
    asset_id: Mapped[str] = mapped_column(Text, default="", nullable=False)
    first_asset_id: Mapped[str] = mapped_column(Text, default="", nullable=False)
    detail: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class AssetAnnotation(Base):
    __tablename__ = "asset_annotations"
    asset_id: Mapped[str] = mapped_column(Text, ForeignKey("assets.id", ondelete="CASCADE"), primary_key=True)
    discipline: Mapped[str] = mapped_column(Text, default="待分类", nullable=False)
    subfield: Mapped[str] = mapped_column(Text, default="待分类", nullable=False)
    image_type: Mapped[str] = mapped_column(Text, default="", nullable=False)
    knowledge_point: Mapped[str] = mapped_column(Text, default="待生成", nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    image_issue: Mapped[str] = mapped_column(Text, default="", nullable=False)
    review_status: Mapped[str] = mapped_column(Text, default="pending", nullable=False)
    reviewer: Mapped[str] = mapped_column(Text, default="", nullable=False)
    review_note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    ai_stage_state: Mapped[str] = mapped_column(Text, default="raw_collected", nullable=False)
    ai_reason: Mapped[str] = mapped_column(Text, default="", nullable=False)
    ai_error: Mapped[str] = mapped_column(Text, default="", nullable=False)
    suggestion_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    audit_target: Mapped[str] = mapped_column(Text, default="record", nullable=False)
    audit_status: Mapped[str] = mapped_column(Text, default="pending", nullable=False)
    audit_summary: Mapped[str] = mapped_column(Text, default="", nullable=False)
    audit_issues_json: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"), nullable=False)
    audit_fix_instruction: Mapped[str] = mapped_column(Text, default="", nullable=False)
    audit_model: Mapped[str] = mapped_column(Text, default="", nullable=False)
    audit_attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    audited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    audited_content_hash: Mapped[str] = mapped_column(Text, default="", nullable=False)
    standard_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    target_context_json: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"), nullable=False)
    active_job_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    edited_by_human: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    reviewed_by_human: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class AssetEvent(Base):
    __tablename__ = "asset_events"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    asset_id: Mapped[str] = mapped_column(Text, ForeignKey("assets.id", ondelete="CASCADE"), nullable=False)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    detail: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class ModelUsage(Base):
    __tablename__ = "model_usage"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    model_call_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("model_call_logs.id", ondelete="SET NULL"), nullable=True)
    asset_id: Mapped[str] = mapped_column(Text, default="", nullable=False)
    site_id: Mapped[str] = mapped_column(Text, default="", nullable=False)
    stage: Mapped[str] = mapped_column(Text, default="", nullable=False)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    provider: Mapped[str] = mapped_column(Text, default="", nullable=False)
    provider_connection_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    usage_known: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    input_price_per_million: Mapped[float | None] = mapped_column(Numeric(14, 6), nullable=True)
    cache_read_price_per_million: Mapped[float | None] = mapped_column(Numeric(14, 6), nullable=True)
    output_price_per_million: Mapped[float | None] = mapped_column(Numeric(14, 6), nullable=True)
    cost: Mapped[float | None] = mapped_column(Numeric(18, 8), nullable=True)
    currency: Mapped[str] = mapped_column(Text, default="USD", nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class ModelCallLog(Base):
    __tablename__ = "model_call_logs"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    logical_call_id: Mapped[str] = mapped_column(Text, nullable=False)
    attempt_no: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    parent_call_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    provider: Mapped[str] = mapped_column(Text, default="", nullable=False)
    provider_connection_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    provider_connection_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    endpoint: Mapped[str] = mapped_column(Text, nullable=False)
    action: Mapped[str] = mapped_column(Text, default="", nullable=False)
    stage: Mapped[str] = mapped_column(Text, default="unattributed", nullable=False)
    site_id: Mapped[str] = mapped_column(Text, default="", nullable=False)
    asset_id: Mapped[str] = mapped_column(Text, default="", nullable=False)
    job_id: Mapped[str] = mapped_column(Text, default="", nullable=False)
    status: Mapped[str] = mapped_column(Text, default="started", nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    request_payload: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"), nullable=False)
    response_payload: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"), nullable=False)
    raw_response: Mapped[str] = mapped_column(Text, default="", nullable=False)
    error_type: Mapped[str] = mapped_column(Text, default="", nullable=False)
    error_detail: Mapped[str] = mapped_column(Text, default="", nullable=False)
    image_metadata: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"), nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    usage_known: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    input_price_per_million: Mapped[float | None] = mapped_column(Numeric(14, 6), nullable=True)
    cache_read_price_per_million: Mapped[float | None] = mapped_column(Numeric(14, 6), nullable=True)
    output_price_per_million: Mapped[float | None] = mapped_column(Numeric(14, 6), nullable=True)
    cost: Mapped[float | None] = mapped_column(Numeric(18, 8), nullable=True)
    currency: Mapped[str] = mapped_column(Text, default="USD", nullable=False)
    search_text: Mapped[str] = mapped_column(Text, default="", nullable=False)


class SystemAlert(Base):
    __tablename__ = "system_alerts"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    fingerprint: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(Text, default="warning", nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    detail: Mapped[str] = mapped_column(Text, default="", nullable=False)
    site_id: Mapped[str] = mapped_column(Text, default="", nullable=False)
    status: Mapped[str] = mapped_column(Text, default="active", nullable=False)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AlertEmailEvent(Base):
    __tablename__ = "alert_email_events"
    __table_args__ = (UniqueConstraint("alert_id", "event_type", name="uq_alert_email_event"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    alert_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("system_alerts.id", ondelete="CASCADE"), nullable=False)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"), nullable=False)
    status: Mapped[str] = mapped_column(Text, default="pending", nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    last_error: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class UsageReportDelivery(Base):
    __tablename__ = "usage_report_deliveries"
    __table_args__ = (UniqueConstraint("dedupe_key", name="uq_usage_report_delivery_dedupe"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    dedupe_key: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    scheduled_for: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    subject: Mapped[str] = mapped_column(Text, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, default="pending", nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    claim_token: Mapped[str] = mapped_column(Text, default="", nullable=False)
    last_error: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DiscoveryJob(Base):
    __tablename__ = "discovery_jobs"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    discipline: Mapped[str] = mapped_column(Text, default="", nullable=False)
    topic: Mapped[str] = mapped_column(Text, default="", nullable=False)
    target_sites: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    target_images: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    prefer_ledger: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    auto_collect: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    auto_process_ai: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    state: Mapped[str] = mapped_column(Text, default="queued", nullable=False)
    search_rounds: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    empty_rounds: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    round_had_candidate: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    search_page_json: Mapped[list[Any]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"), nullable=False)
    detail: Mapped[str] = mapped_column(Text, default="", nullable=False)
    error: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class DiscoveryCandidate(Base):
    __tablename__ = "discovery_candidates"
    discovery_id: Mapped[str] = mapped_column(Text, ForeignKey("discovery_jobs.id", ondelete="CASCADE"), primary_key=True)
    url: Mapped[str] = mapped_column(Text, primary_key=True)
    origin_url: Mapped[str] = mapped_column(Text, default="", nullable=False)
    site_id: Mapped[str | None] = mapped_column(Text, ForeignKey("sites.id", ondelete="SET NULL"), nullable=True)
    state: Mapped[str] = mapped_column(Text, default="pending", nullable=False)
    detail: Mapped[str] = mapped_column(Text, default="", nullable=False)
    ordinal: Mapped[int] = mapped_column(BigInteger, Identity(), nullable=False)


class SourceImport(Base):
    __tablename__ = "source_imports"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    filename: Mapped[str] = mapped_column(Text, nullable=False)
    format: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    job_id: Mapped[str] = mapped_column(Text, nullable=False)
    completed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class SourceImportRow(Base):
    __tablename__ = "source_import_rows"
    import_id: Mapped[str] = mapped_column(Text, ForeignKey("source_imports.id", ondelete="CASCADE"), primary_key=True)
    ordinal: Mapped[int] = mapped_column(Integer, primary_key=True)
    location: Mapped[str] = mapped_column(Text, nullable=False)
    raw: Mapped[str] = mapped_column(Text, nullable=False)
    values_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, default="", nullable=False)
    site_id: Mapped[str | None] = mapped_column(Text, ForeignKey("sites.id", ondelete="SET NULL"), nullable=True)


class AiBatchJob(Base):
    __tablename__ = "ai_batch_jobs"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    mode: Mapped[str] = mapped_column(Text, nullable=False)  # screen | generate | audit | pipeline
    status: Mapped[str] = mapped_column(Text, default="queued", nullable=False)
    site_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    processed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    succeeded: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    unrelated: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    uncertain: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    audit_passed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    audit_blocked: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    skipped: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class AiBatchItem(Base):
    __tablename__ = "ai_batch_items"
    batch_id: Mapped[str] = mapped_column(Text, ForeignKey("ai_batch_jobs.id", ondelete="CASCADE"), primary_key=True)
    asset_id: Mapped[str] = mapped_column(Text, primary_key=True)
    status: Mapped[str] = mapped_column(Text, default="queued", nullable=False)
    result_state: Mapped[str] = mapped_column(Text, default="", nullable=False)
    detail: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        Index("jobs_active_scope", "scope", unique=True, postgresql_where=text("status IN ('queued','running')")),
        Index("jobs_listing", "created_at", "id"),
        Index("jobs_stale", "lease_until", postgresql_where=text("status='running'")),
    )
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    scope: Mapped[str] = mapped_column(Text, nullable=False)
    queue: Mapped[str] = mapped_column(Text, nullable=False)
    site_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    run_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    asset_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    discovery_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    batch_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, default="queued", nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"), nullable=False)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    processed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error: Mapped[str] = mapped_column(Text, default="", nullable=False)
    error_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    external_call: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class JobOutbox(Base):
    __tablename__ = "job_outbox"
    job_id: Mapped[str] = mapped_column(Text, ForeignKey("jobs.id", ondelete="CASCADE"), primary_key=True)
    publish_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class V1MigrationReceipt(Base):
    __tablename__ = "v1_migration_receipt"
    __table_args__ = (CheckConstraint("singleton = 1", name="ck_v1_migration_singleton"),)
    singleton: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    source_kind: Mapped[str] = mapped_column(Text, nullable=False)
    fingerprint: Mapped[str] = mapped_column(Text, nullable=False)
    counts: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    migrated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
