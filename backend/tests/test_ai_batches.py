"""Persistent history and per-asset results for bulk AI tasks."""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

from app import config
from app.db import db_session, utcnow
from app.db.models import AiBatchItem, AiBatchJob
from app.main import app
from app.vision import batches


def _create_batch(*, status: str = "completed", total: int = 0, created_at=None) -> str:
    batch_id = str(uuid4())
    with db_session() as db:
        db.add(AiBatchJob(
            id=batch_id,
            mode="pipeline",
            status=status,
            total=total,
            created_at=created_at or utcnow(),
        ))
    return batch_id


def test_batch_history_is_newest_first_and_offset_paginated(isolated_env: Path) -> None:
    now = utcnow()
    ids = [_create_batch(created_at=now - timedelta(minutes=i)) for i in range(23)]

    first = batches.list_ai_batches(limit=20)
    second = batches.list_ai_batches(limit=20, offset=20)

    assert first["total"] == 23
    assert len(first["items"]) == 20
    assert len(second["items"]) == 3
    assert [row["id"] for row in first["items"] + second["items"]] == ids


def test_batch_detail_and_legacy_batch_without_item_records(isolated_env: Path) -> None:
    batch_id = _create_batch(total=2)

    detail = batches.get_ai_batch(batch_id)

    assert detail["batch"]["id"] == batch_id
    assert detail["batch"]["total"] == 2
    assert detail["items"] == []
    assert detail["total"] == 0


def test_batch_worker_persists_success_and_redacted_failure(isolated_env: Path, monkeypatch) -> None:
    batch_id = _create_batch(status="running", total=3)
    asset_ids = ["asset-pass", "asset-fail", "asset-unrelated"]
    with db_session() as db:
        db.add_all(AiBatchItem(batch_id=batch_id, asset_id=asset_id) for asset_id in asset_ids)

    monkeypatch.setenv("VISION_API_KEY", "test-secret-key")

    def process(asset_id: str, **_kwargs):
        if asset_id == "asset-fail":
            raise RuntimeError("provider rejected test-secret-key")
        if asset_id == "asset-unrelated":
            return {"ai_stage_state": "unrelated", "reason": "not relevant"}
        return {"ai_stage_state": "audit_passed", "audit_summary": "passed"}

    progress: list[int] = []
    result = batches.handle_vision_batch(
        {"id": "job-id", "payload": {"ai_batch_id": batch_id, "asset_ids": asset_ids, "mode": "pipeline"}},
        process,
        progress.append,
    )

    assert result[0] == "completed"
    assert progress == [1, 2, 3]
    with db_session() as db:
        batch = db.get(AiBatchJob, batch_id)
        items = {item.asset_id: item for item in db.query(AiBatchItem).filter_by(batch_id=batch_id).all()}
    assert batch and batch.status == "completed"
    assert (batch.processed, batch.succeeded, batch.failed, batch.unrelated, batch.audit_passed) == (3, 1, 1, 1, 1)
    assert items["asset-pass"].status == "succeeded"
    assert items["asset-unrelated"].status == "unrelated"
    assert items["asset-fail"].status == "failed"
    assert "test-secret-key" not in items["asset-fail"].detail
    assert "[REDACTED]" in items["asset-fail"].detail


def test_cancelling_batch_marks_queued_items_and_api_pages_history(isolated_env: Path) -> None:
    now = utcnow()
    batch_ids = [_create_batch(created_at=now - timedelta(seconds=index)) for index in range(21)]
    active_id = _create_batch(status="running", total=1)
    with db_session() as db:
        db.add(AiBatchItem(batch_id=active_id, asset_id="pending-asset"))

    client = TestClient(app)
    first = client.get("/api/v1/assets/ai/jobs?limit=20&offset=0")
    second = client.get("/api/v1/assets/ai/jobs?limit=20&offset=20")
    detail = client.get(f"/api/v1/assets/ai/jobs/{batch_ids[-1]}")
    missing = client.get("/api/v1/assets/ai/jobs/missing-batch")

    assert first.status_code == 200 and first.json()["total"] == 22
    assert len(first.json()["items"]) == 20
    assert len(second.json()["items"]) == 2
    assert detail.status_code == 200 and detail.json()["items"] == []
    assert missing.status_code == 404

    assert batches.cancel_ai_batch(active_id)["status"] == "cancelled"
    with db_session() as db:
        item = db.get(AiBatchItem, (active_id, "pending-asset"))
        assert item and item.status == "cancelled"
