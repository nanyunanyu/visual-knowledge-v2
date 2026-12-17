"""Atomic asset ingestion with dual-hash deduplication and optional auto-vision enqueueing."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from .. import constants, jobs
from ..assets import quality as img_quality
from ..db import advisory_lock, db_session, utcnow
from ..db.models import (
    Asset,
    AssetAnnotation,
    AssetEvent,
    AssetHash,
    AssetObservation,
    AssetSourceContext,
    CollectionRun,
    Site,
    SiteScope,
    SiteSeenItem,
)
from ..source_context import normalize_item_context
from ..storage import get_storage
from ..storage.asset_images import next_image_position, write_asset_image


def _clean_filename(resolved_url: str, mime_type: str, asset_id: str) -> str:
    name = Path(urlsplit(resolved_url).path).name
    if Path(name).suffix.lower() not in constants.ALLOWED_IMAGES:
        return f"{asset_id}.{'png' if mime_type == 'image/png' else 'jpg'}"
    stem = re.sub(r"[^\w.-]", "_", Path(name).stem)[:95] or asset_id
    return stem + Path(name).suffix.lower()


def _item_keys(item: dict[str, Any], resolved_url: str, site_url_norm_fn) -> tuple[str, set[str]]:
    raw_url = str(item.get("image_url") or item.get("source_url") or "").strip()
    page_url = str(item.get("page_url") or "").strip()
    source_url = resolved_url or raw_url or page_url
    stable_id = str(item.get("stable_id") or "").strip()[:300]
    keys: set[str] = set()
    for u in (raw_url, resolved_url):
        if u:
            try:
                keys.add(site_url_norm_fn(u))
            except ValueError:
                keys.add(f"raw:{u[:300]}")
    if stable_id:
        keys.add(f"id:script:{stable_id}")
    return source_url, keys


def _mark_seen(session, site_id: str, keys: set[str]) -> None:
    if not keys:
        return
    session.execute(
        pg_insert(SiteSeenItem)
        .values([{"site_id": site_id, "item_key": k} for k in keys])
        .on_conflict_do_nothing()
    )


def record_observation(
    *,
    site_id: str,
    run_id: str,
    sha256: str = "",
    image_url: str = "",
    outcome: str,
    asset_id: str = "",
    first_asset_id: str = "",
    detail: str = "",
    seen_keys: set[str] | None = None,
) -> None:
    with db_session() as db:
        db.add(
            AssetObservation(
                site_id=site_id,
                run_id=run_id,
                sha256=sha256,
                image_url=image_url[:2000],
                outcome=outcome,
                asset_id=asset_id,
                first_asset_id=first_asset_id,
                detail=detail[:500],
            )
        )
        if seen_keys:
            _mark_seen(db, site_id, seen_keys)


def ingest_item_bytes(
    *,
    site_id: str,
    scope_id: str,
    run_id: str,
    adapter_version: int,
    item: dict[str, Any],
    resolved_url: str,
    blob: bytes,
    check: img_quality.ImageCheckResult,
    site_name: str,
    site_license: str,
    target_context: dict[str, Any],
    auto_process_ai: bool,
    seen_keys: set[str],
    capture: dict | None = None,
    original_svg: bytes | None = None,
) -> tuple[str, str | None]:
    """Store validated image bytes atomically with file & pixel hash dedup. Returns (outcome, asset_id_or_None)."""
    storage = get_storage()
    source_url = resolved_url or str(item.get("image_url") or item.get("page_url") or "")
    page_url = str(item.get("page_url") or "")[:2000]
    title = str(item.get("title") or "").strip()[:500]
    source_context = normalize_item_context(item)
    desc = source_context["raw_description"]
    license_name = str(item.get("license") or site_license or "").strip()[:500]
    attribution = str(item.get("attribution") or "").strip()[:1000]

    with db_session() as db:
        advisory_lock(db, f"site:{site_id}", f"digest:{check.sha256}", f"pixel:{check.pixel_sha256}")
        run = db.get(CollectionRun, run_id)
        if run and run.status == "cancelled":
            return "cancelled", None

        if seen_keys:
            already = db.scalar(
                select(SiteSeenItem.item_key).where(SiteSeenItem.site_id == site_id, SiteSeenItem.item_key.in_(seen_keys)).limit(1)
            )
            if already:
                _mark_seen(db, site_id, seen_keys)
                return "known", None

        position = next_image_position(db)
        # File SHA-256 or Pixel SHA-256 deduplication
        prior = db.get(AssetHash, check.sha256)
        dedup_outcome = "duplicate"
        if not prior and check.pixel_sha256:
            prior = db.scalar(select(AssetHash).where(AssetHash.pixel_sha256 == check.pixel_sha256).limit(1))
            if prior:
                dedup_outcome = "pixel_duplicate"

        if prior:
            db.add(
                AssetObservation(
                    site_id=site_id,
                    run_id=run_id,
                    sha256=check.sha256,
                    image_url=source_url[:2000],
                    outcome=dedup_outcome,
                    first_asset_id=prior.first_asset_id,
                    detail="文件内容或像素与已入库资产完全一致",
                )
            )
            _mark_seen(db, site_id, seen_keys)
            site = db.get(Site, site_id)
            if site:
                site.deduped_count += 1
            if run:
                run.items_deduped += 1
            return dedup_outcome, None

        asset_id = uuid4().hex
        filename = _clean_filename(source_url, check.mime_type, asset_id)

        provenance = dict(capture or {})
        if original_svg:
            digest = hashlib.sha256(original_svg).hexdigest()
            provenance.update(original_sha256=digest, original_mime_type="image/svg+xml",
                              original_storage_key=storage.put_bytes(digest, "svg", original_svg))
        storage_key = write_asset_image(storage, position, check.mime_type, blob)
        asset = Asset(
            capture=provenance,
            id=asset_id,
            storage_backend=storage.backend_name,
            storage_key=storage_key,
            image_position=position,
            original_filename=filename,
            mime_type=check.mime_type,
            sha256=check.sha256,
            pixel_sha256=check.pixel_sha256,
            width=check.width,
            height=check.height,
            byte_size=len(blob),
            quality=check.quality,
            quality_note=check.note,
            source_site_id=site_id,
            source_scope_id=scope_id,
            source_run_id=run_id,
            source_url=source_url[:2000],
            page_url=page_url,
            source_name=site_name[:300],
            license=license_name,
            attribution=attribution,
            raw_title=title,
            raw_description=desc,
        )
        db.add(asset)
        db.flush()
        db.add(
            AssetSourceContext(
                asset_id=asset_id,
                raw_description=source_context["raw_description"],
                source_kind=source_context["source_kind"],
                source_url=source_context["source_url"],
                match_method=source_context["match_method"],
                confidence=source_context["confidence"],
                status="unassessed" if desc else "missing",
                reason=source_context["extraction_note"],
            )
        )

        db.add(
            AssetHash(
                sha256=check.sha256,
                pixel_sha256=check.pixel_sha256,
                first_asset_id=asset_id,
                first_site_id=site_id,
                first_source_url=source_url[:2000],
            )
        )
        db.add(
            AssetObservation(
                site_id=site_id,
                run_id=run_id,
                sha256=check.sha256,
                image_url=source_url[:2000],
                outcome="collected",
                asset_id=asset_id,
            )
        )

        initial_ai_state = "recognition_pending" if auto_process_ai else "raw_collected"
        subject = str(target_context.get("subject") or "").strip()
        discipline = constants.VISION_CATEGORIES.get(subject, "待分类")
        subfield = subject if subject in constants.VISION_CATEGORIES else "待分类"

        db.add(
            AssetAnnotation(
                asset_id=asset_id,
                discipline=discipline,
                subfield=subfield,
                knowledge_point="待生成",
                description=desc or title or "待生成知识点解析。",
                ai_stage_state=initial_ai_state,
                target_context_json=target_context,
            )
        )
        db.add(AssetEvent(asset_id=asset_id, action="collected", detail=f"站点 {site_name}，脚本 v{adapter_version}"))
        _mark_seen(db, site_id, seen_keys)

        site = db.get(Site, site_id)
        if site:
            site.ingested_count += 1
        scope = db.get(SiteScope, scope_id)
        if scope:
            scope.ingested_items += 1
        if run:
            run.items_ingested += 1
            run.bytes_downloaded += len(blob)

        if auto_process_ai and check.quality != "reject":
            job_id = jobs.submit(
                db,
                "vision_pipeline",
                scope=f"asset-ai:{asset_id}",
                asset_id=asset_id,
                site_id=site_id,
                run_id=run_id,
                total=1,
            )
            ann = db.get(AssetAnnotation, asset_id)
            if ann:
                ann.active_job_id = job_id

        return "collected", asset_id
