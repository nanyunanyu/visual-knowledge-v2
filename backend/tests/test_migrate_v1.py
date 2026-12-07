"""Tests for full V1 SQLite snapshot migration, secret re-encryption, legacy images, and idempotency."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from cryptography.fernet import Fernet

from app import config
from app.commands.migrate_v1 import migrate_v1
from app.db import db_session
from app.db.models import AppSetting, Asset, AssetAnnotation, DeliveryBatch, Project, Site, SiteAdapter, SiteScope
from app.storage import get_storage
from tests.conftest import make_textured_png


def _build_v1_snapshot(tmp_path: Path) -> tuple[Path, Path, Path, str]:
    v1_db = tmp_path / "v1.sqlite"
    v1_img_dir = tmp_path / "v1_images"
    v1_sec_dir = tmp_path / "v1_secrets"
    v1_img_dir.mkdir()
    v1_sec_dir.mkdir()

    v1_key = Fernet.generate_key()
    (v1_sec_dir / "provider.key").write_bytes(v1_key)
    v1_cipher = Fernet(v1_key)
    encrypted_api_key = v1_cipher.encrypt(b"sk-v1-legacy-api-key-999").decode("utf-8")

    img_bytes = make_textured_png(480, 360, seed=321)
    (v1_img_dir / "rec1.png").write_bytes(img_bytes)

    conn = sqlite3.connect(v1_db)
    conn.executescript(
        """
        CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT, created_at TEXT, updated_at TEXT);
        CREATE TABLE batches (id TEXT PRIMARY KEY, project_id TEXT, name TEXT, status TEXT, source_name TEXT, archived_at TEXT, created_at TEXT);
        CREATE TABLE sources (
            id TEXT PRIMARY KEY, name TEXT, url TEXT, category TEXT, disciplines TEXT, image_types TEXT,
            estimated_scale TEXT, license TEXT, acquisition TEXT, priority TEXT, notes TEXT,
            access_policy TEXT, extra_hosts TEXT, deleted_at TEXT, created_at TEXT, updated_at TEXT
        );
        CREATE TABLE gallery_sources (
            source_id TEXT PRIMARY KEY, canonical_url TEXT, origin_url TEXT, state TEXT, last_result TEXT,
            cursor TEXT, subject TEXT, topic TEXT, validation_json TEXT, paused INTEGER, detail TEXT,
            next_at TEXT, last_at TEXT
        );
        CREATE TABLE gallery_aliases (url TEXT PRIMARY KEY, source_id TEXT);
        CREATE TABLE gallery_adapters (
            source_id TEXT, version INTEGER, kind TEXT, script_code TEXT, script_sha256 TEXT,
            rule TEXT, strategy_summary TEXT, enabled INTEGER, disabled_reason TEXT, created_at TEXT
        );
        CREATE TABLE gallery_seen (source_id TEXT, item_key TEXT);
        CREATE TABLE gallery_scan_pages (source_id TEXT, url TEXT);
        CREATE TABLE records (
            id TEXT PRIMARY KEY, stored_file TEXT, file TEXT, image_sha256 TEXT, quality TEXT,
            quality_note TEXT, batch_id TEXT, discipline TEXT, subfield TEXT, image_type TEXT,
            knowledge_point TEXT, description TEXT, status TEXT, reviewer TEXT, review_note TEXT,
            created_at TEXT, updated_at TEXT
        );
        CREATE TABLE provenance (
            record_id TEXT PRIMARY KEY, source_id TEXT, source_url TEXT, source_name TEXT,
            license TEXT, attribution TEXT, usage_scope TEXT, verified INTEGER
        );
        CREATE TABLE record_vision (
            record_id TEXT PRIMARY KEY, relevance TEXT, generation TEXT, audit_status TEXT,
            image_issue TEXT, reason TEXT, error TEXT, suggestion_json TEXT, audit_target TEXT,
            audit_summary TEXT, audit_issues_json TEXT, audit_fix_instruction TEXT,
            audit_model TEXT, audit_attempts INTEGER, audited_at TEXT, audited_content_hash TEXT,
            standard_version INTEGER, target_context TEXT
        );
        CREATE TABLE events (record_id TEXT, action TEXT, detail TEXT, created_at TEXT);
        CREATE TABLE image_hashes (sha256 TEXT PRIMARY KEY, record_id TEXT, first_source_id TEXT, first_source_url TEXT);
        CREATE TABLE image_observations (source_id TEXT, batch_id TEXT, sha256 TEXT, image_url TEXT, outcome TEXT, record_id TEXT, first_record_id TEXT, created_at TEXT);
        CREATE TABLE model_usage (record_id TEXT, stage TEXT, model TEXT, input_tokens INTEGER, output_tokens INTEGER, status TEXT, created_at TEXT);
        """
    )

    conn.execute("INSERT INTO app_settings VALUES (?, ?)", ("vision.api_key_ciphertext", encrypted_api_key))
    conn.execute("INSERT INTO app_settings VALUES (?, ?)", ("vision.model", "gpt-5.4-mini"))
    conn.execute("INSERT INTO projects VALUES (?, ?, ?, ?)", ("proj-med", "Medical V1", "2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z"))
    conn.execute("INSERT INTO batches VALUES (?, ?, ?, ?, ?, ?, ?)", ("batch-1", "proj-med", "V1 Anatomy Batch", "ready", "Atlas", None, "2026-01-01T00:00:00Z"))

    # Source 1: had cursor & active python_script -> should migrate as partial with preserved cursor
    conn.execute(
        "INSERT INTO sources VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("src-1", "NIH Legacy", "https://bioart.niaid.nih.gov/", "健康与医学", "基础医学", "结构图", "~2000", "CC0", "", "high", "", "auto", "cdn.example.org", None, "2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z"),
    )
    conn.execute(
        "INSERT INTO gallery_sources VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("src-1", "https://bioart.niaid.nih.gov/", "", "ready", "partial", "page=7", "基础医学", "心脏", "[]", 0, "", None, "2026-01-02T00:00:00Z"),
    )
    conn.execute(
        "INSERT INTO gallery_adapters VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("src-1", 1, "python_script", "def collect(ctx):\n    yield {'event':'done','exhausted':True}", "", "{}", "v1 py script", 1, "", "2026-01-01T00:00:00Z"),
    )

    # Source 2: V1 said ready + succeeded without exhaustion semantics -> needs_coverage_check=True
    conn.execute(
        "INSERT INTO sources VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("src-2", "Legacy Ready Site", "https://example.org/atlas", "理学", "物理学", "", "500", "CC-BY", "", "medium", "", "auto", "", None, "2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z"),
    )
    conn.execute(
        "INSERT INTO gallery_sources VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("src-2", "https://example.org/atlas", "", "ready", "succeeded", "", "物理学", "", "[]", 0, "", None, "2026-01-02T00:00:00Z"),
    )

    # Source 3: Alias pointing to src-1 (should be remapped!)
    conn.execute(
        "INSERT INTO sources VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("src-3-alias", "NIH Alias", "https://bioart.niaid.nih.gov/?ref=alias", "", "", "", "", "", "", "", "", "auto", "", None, "2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z"),
    )
    conn.execute(
        "INSERT INTO gallery_sources VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("src-3-alias", "https://bioart.niaid.nih.gov/", "", "alias", "", "", "", "", "[]", 0, "", None, None),
    )
    conn.execute("INSERT INTO gallery_aliases VALUES (?, ?)", ("https://bioart.niaid.nih.gov/", "src-1"))

    conn.execute("INSERT INTO gallery_seen VALUES (?, ?)", ("src-3-alias", "url:https://bioart.niaid.nih.gov/img/1.png"))
    conn.execute("INSERT INTO gallery_scan_pages VALUES (?, ?)", ("src-1", "https://bioart.niaid.nih.gov/?page=1"))

    conn.execute(
        "INSERT INTO records VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("rec-1", "rec1.png", "heart_v1.png", "", "pass", "", "batch-1", "医药卫生", "人体解剖学", "结构图", "心肌层次结构", "详细解析文本", "approved", "Admin", "OK", "2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z"),
    )
    conn.execute(
        "INSERT INTO provenance VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("rec-1", "src-3-alias", "https://bioart.niaid.nih.gov/heart.png", "NIH Legacy", "CC0", "", "internal_research", 1),
    )
    conn.execute(
        "INSERT INTO record_vision VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("rec-1", "related", "succeeded", "passed", "", "医学相关", "", None, "record", "审核通过", "[]", "", "gpt-5.4", 1, "2026-01-02T00:00:00Z", "abc", 1, json.dumps({"subject": "人体解剖学"})),
    )
    conn.execute("INSERT INTO events VALUES (?, ?, ?, ?)", ("rec-1", "collected", "v1 collected", "2026-01-01T00:00:00Z"))
    conn.execute("INSERT INTO model_usage VALUES (?, ?, ?, ?, ?, ?, ?)", ("rec-1", "generation", "gpt-5.4-mini", 100, 200, "succeeded", "2026-01-01T00:00:00Z"))
    conn.commit()
    conn.close()
    return v1_db, v1_img_dir, v1_sec_dir, encrypted_api_key


def test_v1_migration_dry_run_commit_reencrypt_and_idempotency(isolated_env: Path, tmp_path: Path, monkeypatch):
    v1_db, v1_img_dir, v1_sec_dir, _ = _build_v1_snapshot(tmp_path)
    monkeypatch.setenv("V1_IMAGES_DIR", str(v1_img_dir))

    # 1. Dry-run rolls back cleanly
    dry = migrate_v1(from_sqlite=v1_db, v1_images_dir=v1_img_dir, v1_secrets_dir=v1_sec_dir, verify_images=True, dry_run=True)
    assert dry["status"] == "dry_run_validated"
    assert dry["counts"]["sites"] == 2  # Alias collapsed into src-1
    assert dry["counts"]["assets"] == 1
    assert dry["counts"]["missing_images"] == 0
    with db_session() as db:
        assert db.query(Site).count() == 0
        assert db.query(Asset).count() == 0

    # 2. Live migration in-place
    res = migrate_v1(from_sqlite=v1_db, v1_images_dir=v1_img_dir, v1_secrets_dir=v1_sec_dir, image_mode="in-place", verify_images=True, dry_run=False)
    assert res["status"] == "migrated"

    with db_session() as db:
        s1 = db.get(Site, "src-1")
        s2 = db.get(Site, "src-2")
        assert s1 is not None and s1.collection_status == "partial" and s1.needs_coverage_check is False
        assert s2 is not None and s2.collection_status == "script_ready" and s2.needs_coverage_check is True
        sc1 = db.query(SiteScope).filter(SiteScope.site_id == "src-1").one()
        assert sc1.cursor == "page=7" and sc1.status == "partial"
        assert db.query(SiteAdapter).filter(SiteAdapter.site_id == "src-1").count() == 1

        asset = db.get(Asset, "rec-1")
        ann = db.get(AssetAnnotation, "rec-1")
        assert asset is not None
        assert asset.source_site_id == "src-1"  # Remapped from src-3-alias!
        assert asset.storage_key == "legacy/rec1.png"
        assert ann is not None and ann.ai_stage_state == "audit_passed" and ann.audit_status == "passed"
        assert db.get(Project, "proj-med") is not None
        assert db.get(DeliveryBatch, "batch-1") is not None

        # Verify V2 Fernet cipher decrypts re-encrypted secret properly
        row_secret = db.get(AppSetting, "vision.api_key_ciphertext")
        assert row_secret is not None
        decrypted = config.settings_cipher(create=False).decrypt(row_secret.value.encode()).decode()
        assert decrypted == "sk-v1-legacy-api-key-999"

    # Legacy file readable transparently via LocalBucketStorage
    assert get_storage().exists("legacy/rec1.png")

    # 3. Second execution is idempotent
    res_again = migrate_v1(from_sqlite=v1_db, v1_images_dir=v1_img_dir, v1_secrets_dir=v1_sec_dir)
    assert res_again["status"] == "already_migrated"
