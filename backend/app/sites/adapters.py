"""Site script adapter CRUD, manual editing, and version activation."""
from __future__ import annotations

import hashlib
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field
from sqlalchemy import func, select

from ..collection import sandbox_client, verifier
from ..db import advisory_lock, db_session, utcnow
from ..db.models import Site, SiteAdapter
from ..errors import BusinessError
from .. import jobs


class AdapterDraftInput(BaseModel):
    script_code: str = Field(min_length=1, max_length=250_000)
    strategy_summary: str = Field(default="人工编辑脚本", max_length=1000)
    origin: str = Field(default="manual_edited", pattern="^(manual_edited|repo_synced|agent_generated)$")
    manifest: dict[str, Any] = Field(default_factory=dict)
    activate: bool = False


class AdapterToggleInput(BaseModel):
    enabled: bool
    reason: str = Field(default="", max_length=500)


def save_adapter_version(
    site_id: str,
    *,
    script_code: str,
    strategy_summary: str,
    origin: str = "manual_edited",
    manifest: dict[str, Any] | None = None,
    verification_status: str = "draft",
    verification_report: dict[str, Any] | None = None,
    activate: bool = False,
) -> dict[str, Any]:
    try:
        sandbox_client.validate_script(script_code)
    except ValueError as exc:
        raise BusinessError(422, str(exc)) from exc

    sha = hashlib.sha256(script_code.encode("utf-8")).hexdigest()
    with db_session() as db:
        advisory_lock(db, f"site:{site_id}")
        jobs.verify_lease(db)
        site = db.get(Site, site_id)
        if not site or site.deleted_at is not None:
            raise BusinessError(404, "站点不存在")
        max_ver = db.scalar(select(func.coalesce(func.max(SiteAdapter.version), 0)).where(SiteAdapter.site_id == site_id)) or 0
        ad = SiteAdapter(
            id=str(uuid4()),
            site_id=site_id,
            version=max_ver + 1,
            origin=origin,
            manifest_json=manifest or {},
            script_code=script_code,
            script_sha256=sha,
            strategy_summary=strategy_summary.strip() or "自定义采集脚本",
            verification_status=verification_status,
            verification_report_json=verification_report or {},
            enabled=True,
        )
        db.add(ad)
        db.flush()
        if activate:
            verifier.require_activation(db, site, ad)
            verifier.apply_manifest(db, site, ad.manifest_json)
            site.active_adapter_id = ad.id
            if site.collection_status in {"discovered", "mapped", "blocked", "suspect_incomplete"}:
                site.collection_status = "script_ready"
            site.updated_at = utcnow()
        return {
            "id": ad.id,
            "site_id": site_id,
            "version": ad.version,
            "origin": ad.origin,
            "script_sha256": ad.script_sha256,
            "verification_status": ad.verification_status,
            "enabled": ad.enabled,
            "active": site.active_adapter_id == ad.id,
        }


def save_manual_draft(site_id: str, payload: AdapterDraftInput) -> dict[str, Any]:
    return save_adapter_version(
        site_id,
        script_code=payload.script_code,
        strategy_summary=payload.strategy_summary,
        origin=payload.origin,
        manifest=payload.manifest,
        verification_status="draft",
        activate=payload.activate,
    )


def activate_adapter(site_id: str, adapter_id: str) -> dict[str, Any]:
    with db_session() as db:
        advisory_lock(db, f"site:{site_id}")
        site = db.get(Site, site_id)
        ad = db.get(SiteAdapter, adapter_id)
        if not site or site.deleted_at is not None or not ad or ad.site_id != site_id:
            raise BusinessError(404, "站点或脚本版本不存在")
        verifier.require_activation(db, site, ad)
        verifier.apply_manifest(db, site, ad.manifest_json)
        site.active_adapter_id = ad.id
        if site.collection_status in {"discovered", "mapped"}:
            site.collection_status = "script_ready"
        site.updated_at = utcnow()
        return {"ok": True, "active_adapter_id": ad.id, "version": ad.version}


def toggle_adapter(site_id: str, adapter_id: str, payload: AdapterToggleInput) -> dict[str, Any]:
    with db_session() as db:
        advisory_lock(db, f"site:{site_id}")
        ad = db.get(SiteAdapter, adapter_id)
        if not ad or ad.site_id != site_id:
            raise BusinessError(404, "脚本版本不存在")
        ad.enabled = payload.enabled
        ad.disabled_reason = "" if payload.enabled else (payload.reason.strip() or "人工停用")
        return {"ok": True, "adapter_id": ad.id, "enabled": ad.enabled, "disabled_reason": ad.disabled_reason}
