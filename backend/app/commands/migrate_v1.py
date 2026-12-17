"""Full V1-to-V2 data migration (PostgreSQL or SQLite snapshot + images + secrets)."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from cryptography.fernet import Fernet
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import make_url

from .. import config, constants
from ..assets import quality as img_quality
from ..db import db_session, engine as v2_engine, utcnow
from ..db.models import (
    AppSetting,
    Asset,
    AssetAnnotation,
    AssetEvent,
    AssetHash,
    AssetObservation,
    DeliveryBatch,
    ModelUsage,
    Project,
    Site,
    SiteAdapter,
    SiteAlias,
    SiteScope,
    SiteScopePage,
    SiteSeenItem,
    V1MigrationReceipt,
)
from ..sites import url_utils
from ..storage import get_storage
from ..storage.asset_images import next_image_position, write_asset_image


def _parse_dt(value: Any, *, default_now: bool = False) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    raw = str(value or "").strip()
    if not raw:
        return utcnow() if default_now else None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return utcnow() if default_now else None


def _parse_json(raw: Any, fallback: Any):
    if isinstance(raw, (dict, list)):
        return raw
    txt = str(raw or "").strip()
    if not txt:
        return fallback
    try:
        return json.loads(txt)
    except ValueError:
        return fallback


def _map_ai_state(rv: dict[str, Any] | None) -> str:
    if not rv:
        return "raw_collected"
    rel = rv.get("relevance") or "pending"
    gen = rv.get("generation") or "pending"
    aud = rv.get("audit_status") or "pending"
    if rel in {"unrelated", "uncertain"}:
        return rel
    if gen == "succeeded":
        if aud == "passed":
            return "audit_passed"
        if aud == "blocked":
            return "audit_blocked"
        if aud == "failed":
            return "audit_failed"
        return "generated"
    if rel == "failed":
        return "recognition_failed"
    if gen == "failed":
        return "generation_failed"
    if rel == "related":
        return "generation_pending"
    return "raw_collected"


def _load_v1_rows(from_pg: str | None, from_sqlite: Path | None) -> tuple[dict[str, list[dict[str, Any]]], str]:
    tables = [
        "app_settings",
        "projects",
        "batches",
        "sources",
        "gallery_sources",
        "gallery_aliases",
        "gallery_adapters",
        "gallery_seen",
        "gallery_scan_pages",
        "records",
        "provenance",
        "record_vision",
        "events",
        "image_hashes",
        "image_observations",
        "model_usage",
    ]
    data: dict[str, list[dict[str, Any]]] = {t: [] for t in tables}

    if from_pg:
        url = make_url(from_pg).set(drivername="postgresql+psycopg")
        src_engine = create_engine(url)
        try:
            with src_engine.connect() as conn:
                existing = {
                    r[0]
                    for r in conn.execute(
                        text("SELECT tablename FROM pg_tables WHERE schemaname = current_schema()")
                    ).all()
                }
                for tbl in tables:
                    if tbl in existing:
                        rows = conn.execute(text(f'SELECT * FROM "{tbl}"')).mappings().all()
                        data[tbl] = [dict(r) for r in rows]
        finally:
            src_engine.dispose()
        fp_src = f"pg:{from_pg}:{len(data['sources'])}:{len(data['records'])}"
        return data, hashlib.sha256(fp_src.encode()).hexdigest()

    assert from_sqlite is not None
    with sqlite3.connect(f"{from_sqlite.resolve().as_uri()}?mode=ro", uri=True) as conn:
        conn.row_factory = sqlite3.Row
        existing = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        for tbl in tables:
            if tbl in existing:
                rows = conn.execute(f'SELECT * FROM "{tbl}"').fetchall()
                data[tbl] = [dict(r) for r in rows]
    fp = hashlib.file_digest(from_sqlite.open("rb"), "sha256").hexdigest()
    return data, fp


def migrate_v1(
    *,
    from_pg: str | None = None,
    from_sqlite: Path | None = None,
    v1_images_dir: Path | None = None,
    v1_secrets_dir: Path | None = None,
    image_mode: str = "in-place",
    verify_images: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    if not from_pg and not from_sqlite:
        raise ValueError("必须指定 --from-pg 或 --from-sqlite")
    if image_mode not in {"in-place", "copy", "hardlink"}:
        raise ValueError("image-mode 仅支持 in-place, copy, hardlink")

    v1, fingerprint = _load_v1_rows(from_pg, from_sqlite)
    source_kind = "postgresql" if from_pg else "sqlite"
    storage = get_storage()

    v1_cipher = None
    if v1_secrets_dir and (v1_secrets_dir / "provider.key").is_file():
        v1_cipher = Fernet((v1_secrets_dir / "provider.key").read_bytes())

    v2_cipher = None if dry_run else config.settings_cipher(create=True)

    counts: dict[str, int] = {}
    with db_session() as db:
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('v1-migration', 0))"))
        existing_receipt = db.get(V1MigrationReceipt, 1)
        if existing_receipt:
            if existing_receipt.fingerprint == fingerprint:
                return {"status": "already_migrated", "counts": existing_receipt.counts}
            raise RuntimeError("V2 数据库已导入过另一份 V1 快照")
        if db.scalar(select(func.count(Site.id))) or db.scalar(select(func.count(Asset.id))):
            raise RuntimeError("目标 V2 数据库非空，请使用空库执行全量迁移")

        # 1. Projects
        proj_count = 0
        valid_proj_ids = {"ungrouped"}
        for row in v1["projects"]:
            if row["id"] == "ungrouped":
                continue
            db.add(
                Project(
                    id=row["id"],
                    name=row["name"],
                    created_at=_parse_dt(row.get("created_at"), default_now=True),
                    updated_at=_parse_dt(row.get("updated_at"), default_now=True),
                )
            )
            valid_proj_ids.add(row["id"])
            proj_count += 1
        db.flush()
        counts["projects"] = proj_count

        # 2. Delivery Batches
        batch_ids = set()
        for row in v1["batches"]:
            kind = "imported" if row.get("status") == "imported" else "v1_legacy"
            raw_pid = row.get("project_id") or "ungrouped"
            db.add(
                DeliveryBatch(
                    id=row["id"],
                    project_id=raw_pid if raw_pid in valid_proj_ids else "ungrouped",
                    name=row["name"],
                    kind=kind,
                    description=row.get("source_name") or "",
                    archived_at=_parse_dt(row.get("archived_at")),
                    created_at=_parse_dt(row.get("created_at"), default_now=True),
                    updated_at=_parse_dt(row.get("created_at"), default_now=True),
                )
            )
            batch_ids.add(row["id"])
        db.flush()
        counts["delivery_batches"] = len(batch_ids)

        # 3. Sources & Gallery Sources -> Sites + Scopes + Aliases
        gs_by_id = {g["source_id"]: g for g in v1["gallery_sources"]}
        obs_dup_counts: dict[str, int] = {}
        for o in v1["image_observations"]:
            if o.get("outcome") == "duplicate" and o.get("source_id"):
                obs_dup_counts[o["source_id"]] = obs_dup_counts.get(o["source_id"], 0) + 1

        rec_ingested_counts: dict[str, int] = {}
        prov_by_rec = {p["record_id"]: p for p in v1["provenance"]}
        for r in v1["records"]:
            p = prov_by_rec.get(r["id"])
            if p and p.get("source_id"):
                rec_ingested_counts[p["source_id"]] = rec_ingested_counts.get(p["source_id"], 0) + 1

        alias_owner_map: dict[str, str] = {}
        for a in v1["gallery_aliases"]:
            alias_owner_map[a["url"]] = a["source_id"]

        site_id_remap: dict[str, str] = {}
        created_sites: dict[str, Site] = {}
        default_scopes: dict[str, SiteScope] = {}

        for s in v1["sources"]:
            if s.get("deleted_at"):
                continue
            sid = s["id"]
            g = gs_by_id.get(sid)
            if g and g.get("state") == "alias" and g.get("canonical_url") in alias_owner_map:
                owner_id = alias_owner_map[g["canonical_url"]]
                if owner_id != sid:
                    site_id_remap[sid] = owner_id
                    continue

            raw_url = (s.get("url") or "").strip()
            canon = (g or {}).get("canonical_url") or ""
            if not canon and raw_url:
                try:
                    canon = url_utils.normalized_url(raw_url)
                except ValueError:
                    canon = raw_url

            disciplines = url_utils.parse_disciplines(s.get("disciplines") or "")
            subject = (g or {}).get("subject") or next((d for d in disciplines if d in constants.VISION_CATEGORIES), "")
            extra_hosts = [h.strip().lower() for h in (s.get("extra_hosts") or "").split(",") if h.strip()]

            # Determine V2 collection_status cleanly
            v1_state = (g or {}).get("state") or ""
            v1_last = (g or {}).get("last_result") or ""
            v1_cursor = (g or {}).get("cursor") or ""
            needs_check = False
            exhaustion_reason = ""
            if v1_cursor and v1_cursor != "[]":
                col_status = "partial"
                scope_status = "partial"
                exhaustion_reason = "v1_migrated_with_cursor"
            elif v1_last == "partial":
                col_status = "partial"
                scope_status = "partial"
                exhaustion_reason = "v1_migrated_partial"
            elif v1_state in {"ready", "validated"} and v1_last == "succeeded":
                col_status = "script_ready"
                scope_status = "pending"
                needs_check = True
                exhaustion_reason = "v1_migrated_needs_coverage_check"
            elif v1_state == "failed" or v1_last == "failed":
                col_status = "blocked"
                scope_status = "failed"
                exhaustion_reason = "v1_migrated_failed"
            else:
                col_status = "discovered"
                scope_status = "pending"

            site = Site(
                id=sid,
                slug=url_utils.make_slug(s["name"], f"{sid}:{raw_url}"),
                name=s["name"],
                entry_url=raw_url,
                canonical_url=canon,
                origin_url=(g or {}).get("origin_url") or "",
                category=s.get("category") or (constants.VISION_CATEGORIES.get(subject, "") if subject else ""),
                disciplines=disciplines,
                image_types=s.get("image_types") or "",
                estimated_scale=s.get("estimated_scale") or "",
                license=s.get("license") or "",
                acquisition=s.get("acquisition") or "",
                priority=s.get("priority") or "",
                notes=s.get("notes") or "",
                access_policy=s.get("access_policy") or "auto",
                extra_hosts=extra_hosts,
                collection_status=col_status,
                exhaustion_reason=exhaustion_reason,
                auto_process_ai=False,
                schedule_enabled=bool(g and v1_state in {"ready", "validated"} and not g.get("paused")),
                next_run_at=_parse_dt((g or {}).get("next_at")),
                last_run_at=_parse_dt((g or {}).get("last_at")),
                target_subject=subject,
                target_topic=(g or {}).get("topic") or "",
                ingested_count=rec_ingested_counts.get(sid, 0),
                deduped_count=obs_dup_counts.get(sid, 0),
                last_error=(g or {}).get("detail") or "" if col_status == "blocked" else "",
                needs_coverage_check=needs_check,
                created_at=_parse_dt(s.get("created_at"), default_now=True),
                updated_at=_parse_dt(s.get("updated_at"), default_now=True),
            )
            db.add(site)
            created_sites[sid] = site

            scope_url = canon or raw_url or f"https://invalid.local/{sid}"
            sc = SiteScope(
                id=str(uuid4()),
                site_id=sid,
                scope_key="default",
                label="V1 迁移默认入口",
                entry_url=scope_url,
                ingested_items=rec_ingested_counts.get(sid, 0),
                status=scope_status,
                cursor=v1_cursor if v1_cursor != "[]" else "",
                last_run_at=_parse_dt((g or {}).get("last_at")),
            )
            db.add(sc)
            default_scopes[sid] = sc

        db.flush()
        counts["sites"] = len(created_sites)

        # 4. Aliases
        alias_count = 0
        seen_alias_urls: set[str] = set()
        for a in v1["gallery_aliases"]:
            target_sid = site_id_remap.get(a["source_id"], a["source_id"])
            if target_sid in created_sites and a["url"] not in seen_alias_urls:
                db.add(SiteAlias(normalized_url=a["url"], site_id=target_sid))
                seen_alias_urls.add(a["url"])
                alias_count += 1
        for sid, site in created_sites.items():
            if site.canonical_url and site.canonical_url.startswith(("http://", "https://")) and site.canonical_url not in seen_alias_urls:
                db.add(SiteAlias(normalized_url=site.canonical_url, site_id=sid))
                seen_alias_urls.add(site.canonical_url)
                alias_count += 1
        counts["site_aliases"] = alias_count

        # 5. Adapters (preserve python_script adapters)
        adapter_count = 0
        latest_adapter_by_site: dict[str, tuple[int, str, bool]] = {}
        seen_adapter_versions: set[tuple[str, int]] = set()
        for ad in v1["gallery_adapters"]:
            sid = site_id_remap.get(ad["source_id"], ad["source_id"])
            if sid not in created_sites:
                continue
            kind = ad.get("kind") or "declarative"
            code = (ad.get("script_code") or "").strip()
            if kind != "python_script" or not code:
                continue
            ver = int(ad["version"])
            while (sid, ver) in seen_adapter_versions:
                ver += 1
            seen_adapter_versions.add((sid, ver))
            aid = str(uuid4())
            enabled = bool(ad.get("enabled", 1))
            g = gs_by_id.get(sid)
            val_report = {"v1_validation": _parse_json((g or {}).get("validation_json"), [])}
            db.add(
                SiteAdapter(
                    id=aid,
                    site_id=sid,
                    version=ver,
                    origin="v1_migrated",
                    manifest_json=_parse_json(ad.get("rule"), {}),
                    script_code=code,
                    script_sha256=ad.get("script_sha256") or hashlib.sha256(code.encode()).hexdigest(),
                    strategy_summary=ad.get("strategy_summary") or "V1 迁移脚本",
                    verification_status="verified" if enabled else "disabled",
                    verification_report_json=val_report,
                    enabled=enabled,
                    disabled_reason=ad.get("disabled_reason") or "",
                    created_at=_parse_dt(ad.get("created_at"), default_now=True),
                )
            )
            adapter_count += 1
            prev = latest_adapter_by_site.get(sid)
            if not prev or ver > prev[0]:
                latest_adapter_by_site[sid] = (ver, aid, enabled)

        db.flush()
        for sid, (_ver, aid, _en) in latest_adapter_by_site.items():
            created_sites[sid].active_adapter_id = aid
        counts["site_adapters"] = adapter_count

        # 6. Seen items & scan pages
        seen_rows = [
            {"site_id": site_id_remap.get(r["source_id"], r["source_id"]), "item_key": r["item_key"]}
            for r in v1["gallery_seen"]
            if site_id_remap.get(r["source_id"], r["source_id"]) in created_sites
        ]
        for start in range(0, len(seen_rows), 2000):
            db.execute(pg_insert(SiteSeenItem).values(seen_rows[start : start + 2000]).on_conflict_do_nothing())
        counts["site_seen_items"] = len(seen_rows)

        page_rows = [
            {"scope_id": default_scopes[site_id_remap.get(r["source_id"], r["source_id"])].id, "url": r["url"]}
            for r in v1["gallery_scan_pages"]
            if site_id_remap.get(r["source_id"], r["source_id"]) in default_scopes
        ]
        for start in range(0, len(page_rows), 2000):
            db.execute(pg_insert(SiteScopePage).values(page_rows[start : start + 2000]).on_conflict_do_nothing())
        counts["site_scope_pages"] = len(page_rows)

        # 7. Assets + Annotations + Hashes
        rv_by_rec = {rv["record_id"]: rv for rv in v1["record_vision"]}
        asset_count = 0
        missing_images = 0
        asset_ids_present: set[str] = set()
        seen_sha: dict[str, tuple[str, str, str, str]] = {}

        # Scan V1 images directory in one batch so network/SMB mounts stay fast
        v1_files_map: set[str] | None = None
        if v1_images_dir is not None and (verify_images or image_mode in {"copy", "hardlink"}):
            v1_files_map = {entry.name for entry in os.scandir(v1_images_dir) if entry.is_file()}

        first_position = next_image_position(db)
        migration_time = utcnow()
        records = sorted(v1["records"], key=lambda row: (_parse_dt(row.get("created_at")) or migration_time, row["id"]))
        for position, r in enumerate(records, first_position):
            rid = r["id"]
            prov = prov_by_rec.get(rid) or {}
            rv = rv_by_rec.get(rid)
            raw_sid = prov.get("source_id") or ""
            sid = site_id_remap.get(raw_sid, raw_sid)
            if sid not in created_sites:
                sid = None

            stored_file = r["stored_file"]
            sha256 = (r.get("image_sha256") or "").strip()
            pixel_sha = ""
            width = 0
            height = 0
            byte_size = 0
            ext = Path(stored_file).suffix.lower()
            mime = "image/png" if ext == ".png" else "image/jpeg"
            storage_key = f"legacy/{stored_file}"
            storage_backend = "local"

            if v1_files_map is not None:
                fname = Path(stored_file).name
                if fname in v1_files_map:
                    if image_mode in {"copy", "hardlink"} and not dry_run:
                        src_path = v1_images_dir / fname
                        blob = src_path.read_bytes()
                        byte_size = len(blob)
                        chk = img_quality.inspect_image(blob)
                        sha256 = sha256 or chk.sha256
                        pixel_sha = chk.pixel_sha256
                        width = chk.width
                        height = chk.height
                        storage_key = write_asset_image(storage, position, mime, blob)
                        storage_backend = storage.backend_name
                elif verify_images:
                    missing_images += 1

            db.add(
                Asset(
                    id=rid,
                    storage_backend=storage_backend,
                    storage_key=storage_key,
                    image_position=position,
                    original_filename=r["file"],
                    mime_type=mime,
                    sha256=sha256,
                    pixel_sha256=pixel_sha,
                    width=width,
                    height=height,
                    byte_size=byte_size,
                    quality=r.get("quality") or "pass",
                    quality_note=r.get("quality_note") or "",
                    source_site_id=sid,
                    source_scope_id=default_scopes[sid].id if sid and sid in default_scopes else None,
                    delivery_batch_id=r["batch_id"] if r.get("batch_id") in batch_ids else None,
                    source_url=prov.get("source_url") or "",
                    source_name=prov.get("source_name") or "",
                    license=prov.get("license") or "",
                    attribution=prov.get("attribution") or "",
                    usage_scope=prov.get("usage_scope") or "internal_research",
                    license_verified=bool(prov.get("verified")),
                    created_at=_parse_dt(r.get("created_at"), default_now=True),
                    updated_at=_parse_dt(r.get("updated_at"), default_now=True),
                )
            )
            db.add(
                AssetAnnotation(
                    asset_id=rid,
                    discipline=r.get("discipline") or "待分类",
                    subfield=r.get("subfield") or "待分类",
                    image_type=r.get("image_type") or "",
                    knowledge_point=r.get("knowledge_point") or "待生成",
                    description=r.get("description") or "",
                    image_issue=(rv or {}).get("image_issue") or "",
                    review_status=r.get("status") or "pending",
                    reviewer=r.get("reviewer") or "",
                    review_note=r.get("review_note") or "",
                    ai_stage_state=_map_ai_state(rv),
                    ai_reason=(rv or {}).get("reason") or "",
                    ai_error=(rv or {}).get("error") or "",
                    suggestion_json=_parse_json((rv or {}).get("suggestion_json"), None),
                    audit_target=(rv or {}).get("audit_target") or "record",
                    audit_status=(rv or {}).get("audit_status") or "pending",
                    audit_summary=(rv or {}).get("audit_summary") or "",
                    audit_issues_json=_parse_json((rv or {}).get("audit_issues_json"), []),
                    audit_fix_instruction=(rv or {}).get("audit_fix_instruction") or "",
                    audit_model=(rv or {}).get("audit_model") or "",
                    audit_attempts=int((rv or {}).get("audit_attempts") or 0),
                    audited_at=_parse_dt((rv or {}).get("audited_at")),
                    audited_content_hash=(rv or {}).get("audited_content_hash") or "",
                    standard_version=int((rv or {}).get("standard_version") or 1),
                    target_context_json=_parse_json((rv or {}).get("target_context"), {}),
                    updated_at=_parse_dt(r.get("updated_at"), default_now=True),
                )
            )
            asset_ids_present.add(rid)
            asset_count += 1
            if sha256 and sha256 not in seen_sha:
                seen_sha[sha256] = (pixel_sha, rid, sid or "", prov.get("source_url") or "")

        db.flush()
        counts["assets"] = asset_count
        counts["missing_images"] = missing_images

        # Asset hashes
        hash_rows = [
            {
                "sha256": sha,
                "pixel_sha256": vals[0],
                "first_asset_id": vals[1],
                "first_site_id": vals[2],
                "first_source_url": vals[3],
            }
            for sha, vals in seen_sha.items()
        ]
        for h_row in v1["image_hashes"]:
            if h_row["sha256"] not in seen_sha and h_row["record_id"] in asset_ids_present:
                hash_rows.append(
                    {
                        "sha256": h_row["sha256"],
                        "pixel_sha256": "",
                        "first_asset_id": h_row["record_id"],
                        "first_site_id": site_id_remap.get(h_row.get("first_source_id") or "", h_row.get("first_source_id") or ""),
                        "first_source_url": h_row.get("first_source_url") or "",
                    }
                )
        for start in range(0, len(hash_rows), 2000):
            db.execute(pg_insert(AssetHash).values(hash_rows[start : start + 2000]).on_conflict_do_nothing())
        counts["asset_hashes"] = len(hash_rows)

        # 8. Events, observations, model usage
        ev_rows = [
            {
                "asset_id": ev["record_id"],
                "action": ev["action"],
                "detail": ev.get("detail") or "",
                "created_at": _parse_dt(ev.get("created_at"), default_now=True),
            }
            for ev in v1["events"]
            if ev.get("record_id") in asset_ids_present
        ]
        for start in range(0, len(ev_rows), 2000):
            db.execute(AssetEvent.__table__.insert(), ev_rows[start : start + 2000])
        counts["asset_events"] = len(ev_rows)

        obs_rows = [
            {
                "site_id": site_id_remap.get(o.get("source_id") or "", o.get("source_id") or ""),
                "run_id": o.get("batch_id") or "",
                "sha256": o.get("sha256") or "",
                "image_url": (o.get("image_url") or "")[:2000],
                "outcome": o["outcome"],
                "asset_id": o.get("record_id") or "",
                "first_asset_id": o.get("first_record_id") or "",
                "created_at": _parse_dt(o.get("created_at"), default_now=True),
            }
            for o in v1["image_observations"]
        ]
        for start in range(0, len(obs_rows), 2000):
            db.execute(AssetObservation.__table__.insert(), obs_rows[start : start + 2000])
        counts["asset_observations"] = len(obs_rows)

        mu_rows = [
            {
                "asset_id": m.get("record_id") or "",
                "stage": m.get("stage") or "",
                "model": m.get("model") or "",
                "input_tokens": int(m.get("input_tokens") or 0),
                "output_tokens": int(m.get("output_tokens") or 0),
                "status": m.get("status") or "succeeded",
                "created_at": _parse_dt(m.get("created_at"), default_now=True),
            }
            for m in v1["model_usage"]
        ]
        for start in range(0, len(mu_rows), 2000):
            db.execute(ModelUsage.__table__.insert(), mu_rows[start : start + 2000])
        counts["model_usage"] = len(mu_rows)

        # 9. Settings & Encrypted Secrets
        settings_count = 0
        for row in v1["app_settings"]:
            key, val = row["key"], row["value"]
            if key in {"discovery.backfilled", "runtime.sandbox_health"}:
                continue
            if (key.endswith("_ciphertext") or key.startswith("collector.creds.")) and v1_cipher and v2_cipher:
                try:
                    plain = v1_cipher.decrypt(val.encode())
                    val = v2_cipher.encrypt(plain).decode()
                except Exception:
                    continue
            if key.startswith("collector.creds."):
                raw_sid = key.removeprefix("collector.creds.")
                key = f"site.creds.{site_id_remap.get(raw_sid, raw_sid)}"
            db.add(AppSetting(key=key, value=val))
            settings_count += 1
        counts["app_settings"] = settings_count

        if dry_run:
            db.rollback()
            return {"status": "dry_run_validated", "source_kind": source_kind, "counts": counts}

        db.add(V1MigrationReceipt(singleton=1, source_kind=source_kind, fingerprint=fingerprint, counts=counts))
        return {"status": "migrated", "source_kind": source_kind, "counts": counts}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Migrate full V1 data to Visual Knowledge V2")
    parser.add_argument("--from-pg", default=None, help="V1 PostgreSQL connection URL")
    parser.add_argument("--from-sqlite", type=Path, default=None, help="V1 SQLite file path")
    parser.add_argument("--v1-images-dir", type=Path, default=None, help="V1 images directory")
    parser.add_argument("--v1-secrets-dir", type=Path, default=None, help="V1 .secrets directory containing provider.key")
    parser.add_argument("--image-mode", choices=("in-place", "copy", "hardlink"), default="in-place")
    parser.add_argument("--verify-images", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    result = migrate_v1(
        from_pg=args.from_pg,
        from_sqlite=args.from_sqlite,
        v1_images_dir=args.v1_images_dir,
        v1_secrets_dir=args.v1_secrets_dir,
        image_mode=args.image_mode,
        verify_images=args.verify_images,
        dry_run=args.dry_run,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
