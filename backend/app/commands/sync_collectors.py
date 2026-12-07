"""Sync repository-managed collector scripts under collectors/ into the sites database."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy import func, select

from .. import constants
from ..collection import sandbox_client
from ..db import ROOT, advisory_lock, db_session, utcnow
from ..db.models import Site, SiteAdapter, SiteAlias, SiteScope
from ..sites import url_utils


def sync_collectors(collectors_dir: Path | None = None) -> dict[str, Any]:
    root = (collectors_dir or (ROOT / "collectors")).resolve()
    if not root.is_dir():
        return {"synced": 0, "items": []}

    results: list[dict[str, Any]] = []
    for folder in sorted(root.iterdir()):
        if not folder.is_dir():
            continue
        manifest_path = folder / "manifest.json"
        script_path = folder / "collect.py"
        if not manifest_path.is_file() or not script_path.is_file():
            continue
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        script_code = script_path.read_text(encoding="utf-8")
        sandbox_client.validate_script(script_code)

        slug = str(manifest.get("slug") or folder.name).strip()
        name = str(manifest.get("name") or slug).strip()
        entry_url = str(manifest.get("entry_url") or "").strip()
        norm = url_utils.normalized_url(entry_url)
        sha = hashlib.sha256(script_code.encode("utf-8")).hexdigest()
        disciplines = url_utils.parse_disciplines(manifest.get("disciplines") or [])
        subject = next((d for d in disciplines if d in constants.VISION_CATEGORIES), "")

        with db_session() as db:
            advisory_lock(db, "sites-catalog")
            site = db.scalar(select(Site).where(Site.slug == slug))
            if not site:
                alias = db.get(SiteAlias, norm)
                if alias:
                    site = db.get(Site, alias.site_id)
            if not site:
                sid = str(uuid4())
                site = Site(
                    id=sid,
                    slug=slug,
                    name=name,
                    entry_url=entry_url,
                    canonical_url=norm,
                    category=constants.VISION_CATEGORIES.get(subject, ""),
                    disciplines=disciplines,
                    image_types=str(manifest.get("image_types") or ""),
                    estimated_total=int(manifest.get("estimated_total") or 0),
                    license=str(manifest.get("license") or ""),
                    extra_hosts=list(manifest.get("media_hosts") or []),
                    target_subject=subject,
                    collection_status="script_ready",
                )
                db.add(site)
                db.flush()
                if not db.get(SiteAlias, norm):
                    db.add(SiteAlias(normalized_url=norm, site_id=sid))
            else:
                site.name = name
                site.estimated_total = max(site.estimated_total, int(manifest.get("estimated_total") or 0))
                site.extra_hosts = sorted(set([*site.extra_hosts, *(manifest.get("media_hosts") or [])]))
                site.updated_at = utcnow()

            # Sync declared scopes
            scopes_def = manifest.get("scopes") or [{"scope_key": "default", "label": name, "entry_url": entry_url, "estimated_items": site.estimated_total}]
            existing_scopes = {sc.scope_key: sc for sc in db.scalars(select(SiteScope).where(SiteScope.site_id == site.id)).all()}
            for sc_def in scopes_def:
                skey = str(sc_def["scope_key"])
                if skey not in existing_scopes:
                    db.add(
                        SiteScope(
                            id=str(uuid4()),
                            site_id=site.id,
                            scope_key=skey,
                            label=str(sc_def.get("label") or skey),
                            entry_url=str(sc_def.get("entry_url") or entry_url),
                            estimated_items=int(sc_def.get("estimated_items") or 0),
                        )
                    )

            # Create new adapter version if script SHA changed
            active = db.get(SiteAdapter, site.active_adapter_id) if site.active_adapter_id else None
            if not active or active.script_sha256 != sha:
                max_ver = db.scalar(select(func.coalesce(func.max(SiteAdapter.version), 0)).where(SiteAdapter.site_id == site.id)) or 0
                ad = SiteAdapter(
                    id=str(uuid4()),
                    site_id=site.id,
                    version=max_ver + 1,
                    origin="repo_synced",
                    manifest_json=manifest,
                    script_code=script_code,
                    script_sha256=sha,
                    strategy_summary=str(manifest.get("strategy_summary") or f"仓库同步脚本 ({slug})"),
                    verification_status="verified",
                    enabled=True,
                )
                db.add(ad)
                db.flush()
                site.active_adapter_id = ad.id
                if site.collection_status in {"discovered", "mapped"}:
                    site.collection_status = "script_ready"
                results.append({"slug": slug, "site_id": site.id, "adapter_version": ad.version, "action": "updated"})
            else:
                results.append({"slug": slug, "site_id": site.id, "adapter_version": active.version, "action": "unchanged"})

    return {"synced": len(results), "items": results}
