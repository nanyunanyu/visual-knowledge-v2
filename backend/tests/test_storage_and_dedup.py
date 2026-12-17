"""Tests for hash-bucketed local storage, V1 legacy fallback, quality gate, and dual-hash dedup."""
from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image

from app.assets.quality import inspect_image
from app.collection.ingest import ingest_item_bytes
from app.commands.rebatch_images import rebatch_images
from app.db import db_session
from app.db.models import Asset, AssetHash, CollectionRun, Site, SiteScope
from app.sites.service import SiteCreateInput, create_site
from app.storage.local import LocalBucketStorage, bucket_key
from app.storage.asset_images import next_image_position
from tests.conftest import make_textured_png


def test_local_bucket_storage_and_legacy_fallback(tmp_path: Path):
    v1_dir = tmp_path / "v1_images"
    v2_dir = tmp_path / "v2_images"
    v1_dir.mkdir()
    (v1_dir / "old_specimen.jpg").write_bytes(b"legacy-v1-bytes")

    storage = LocalBucketStorage(root=v2_dir, v1_root=v1_dir)
    sha = "ab" + "cd" + ("0" * 60)
    key = storage.put_bytes(sha, "png", b"new-v2-bytes")
    assert key == bucket_key(sha, "png")
    assert key == f"buckets/ab/cd/{sha}.png"
    assert storage.exists(key)
    assert storage.read_bytes(key) == b"new-v2-bytes"
    # Idempotent rewrite returns same key without error
    assert storage.put_bytes(sha, "png", b"new-v2-bytes") == key

    # V1 legacy path resolves via v1_root
    assert storage.exists("legacy/old_specimen.jpg")
    assert storage.read_bytes("legacy/old_specimen.jpg") == b"legacy-v1-bytes"

    # Path traversal is blocked
    with pytest.raises(ValueError):
        storage.read_bytes("../../etc/passwd")
    with pytest.raises(ValueError):
        storage.read_bytes("legacy/../secret.txt")


def test_dual_hash_deduplication_catches_reencoded_image(isolated_env: Path):
    site = create_site(SiteCreateInput(name="Dedup Gallery", entry_url="https://example.org/dedup"))
    site_id = site["id"]
    with db_session() as db:
        scope = db.query(SiteScope).filter(SiteScope.site_id == site_id).one()
        scope_id = scope.id
        run = CollectionRun(id="run-dedup-1", site_id=site_id, trigger_kind="manual", status="running")
        db.add(run)

    # Same pixel image encoded with different PNG compression levels -> different sha256, SAME pixel_sha256
    blob_fast = make_textured_png(512, 384, seed=42, compress_level=1)
    blob_best = make_textured_png(512, 384, seed=42, compress_level=9)
    chk_fast = inspect_image(blob_fast)
    chk_best = inspect_image(blob_best)
    assert chk_fast.quality == "pass"
    assert chk_fast.sha256 != chk_best.sha256
    assert chk_fast.pixel_sha256 == chk_best.pixel_sha256

    out1, asset_id_1 = ingest_item_bytes(
        site_id=site_id,
        scope_id=scope_id,
        run_id="run-dedup-1",
        adapter_version=1,
        item={"image_url": "https://example.org/a.png", "title": "First"},
        resolved_url="https://example.org/a.png",
        blob=blob_fast,
        check=chk_fast,
        site_name="Dedup Gallery",
        site_license="CC0",
        target_context={},
        auto_process_ai=False,
        seen_keys={"url:https://example.org/a.png"},
    )
    assert out1 == "collected"
    assert asset_id_1 is not None

    # Exact byte duplicate from different URL
    out2, asset_id_2 = ingest_item_bytes(
        site_id=site_id,
        scope_id=scope_id,
        run_id="run-dedup-1",
        adapter_version=1,
        item={"image_url": "https://example.org/a_copy.png"},
        resolved_url="https://example.org/a_copy.png",
        blob=blob_fast,
        check=chk_fast,
        site_name="Dedup Gallery",
        site_license="CC0",
        target_context={},
        auto_process_ai=False,
        seen_keys={"url:https://example.org/a_copy.png"},
    )
    assert out2 == "duplicate"
    assert asset_id_2 is None

    # Pixel-identical re-encoded duplicate from another URL
    out3, asset_id_3 = ingest_item_bytes(
        site_id=site_id,
        scope_id=scope_id,
        run_id="run-dedup-1",
        adapter_version=1,
        item={"image_url": "https://example.org/a_recompressed.png"},
        resolved_url="https://example.org/a_recompressed.png",
        blob=blob_best,
        check=chk_best,
        site_name="Dedup Gallery",
        site_license="CC0",
        target_context={},
        auto_process_ai=False,
        seen_keys={"url:https://example.org/a_recompressed.png"},
    )
    assert out3 == "pixel_duplicate"
    assert asset_id_3 is None

    with db_session() as db:
        assert db.query(Asset).count() == 1
        assert db.query(AssetHash).count() == 1
        asset = db.get(Asset, asset_id_1)
        assert asset.image_position == 1
        assert asset.storage_key == "batch_1/00000001.png"
        assert LocalBucketStorage().read_bytes(asset.storage_key) == blob_fast
        s = db.get(Site, site_id)
        assert s is not None and s.ingested_count == 1 and s.deduped_count == 2


def test_rebatch_images_crosses_boundary_and_is_safe_to_repeat(isolated_env: Path):
    storage = LocalBucketStorage()
    storage.write_bytes("legacy/first.png", b"first")
    bucket = storage.put_bytes("cd" * 32, "jpg", b"second")
    with db_session() as db:
        db.add_all([
            Asset(id="first", original_filename="first.png", storage_key="legacy/first.png",
                  mime_type="image/png", image_position=3000),
            Asset(id="second", original_filename="second.jpg", storage_key=bucket,
                  image_position=3001),
        ])

    assert rebatch_images() == {"migrated": 2}
    assert rebatch_images() == {"migrated": 0}
    with db_session() as db:
        assert db.get(Asset, "first").storage_key == "batch_1/00003000.png"
        assert db.get(Asset, "second").storage_key == "batch_2/00003001.jpg"
        assert next_image_position(db) == 3002
    assert storage.read_bytes("batch_1/00003000.png") == storage.read_bytes("legacy/first.png")
    assert storage.read_bytes("batch_2/00003001.jpg") == storage.read_bytes(bucket)


def test_quality_gate_low_res_and_corrupt():
    tiny_buf = io.BytesIO()
    Image.new("RGB", (200, 180), (120, 80, 40)).save(tiny_buf, format="PNG")
    res_low = inspect_image(tiny_buf.getvalue())
    assert res_low.quality == "review"

    res_threshold = inspect_image(make_textured_png(800, 600, seed=7), minimum_resolution=(1200, 900))
    assert res_threshold.quality == "below_resolution"

    res_corrupt = inspect_image(b"not-a-valid-image-payload")
    assert res_corrupt.quality == "reject"
