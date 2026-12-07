"""Tests for vision generation/audit validation, fix retry, manual review, and 7-column CSV+ZIP roundtrip."""
from __future__ import annotations

import asyncio
import csv
import io
import json
import zipfile
from pathlib import Path

import pytest
from fastapi import UploadFile

from app import config
from app.assets.export import export_delivery_zip_stream
from app.assets.quality import inspect_image
from app.assets.service import AssetEditInput, AssetReviewInput, edit_annotation, review_asset
from app.batches.service import DeliveryBatchCreateInput, ProjectInput, create_delivery_batch, create_project, import_dataset_zip
from app.collection.ingest import ingest_item_bytes
from app.db import db_session
from app.db.models import Asset, AssetAnnotation, CollectionRun, SiteScope
from app.errors import BusinessError
from app.sites.service import SiteCreateInput, create_site
from app.vision import service as vision_svc
from tests.conftest import make_textured_png

LONG_EXPLANATION = (
    "图示清晰展示了人体心血管系统中的主动脉弓及其主要分支结构。"
    "从解剖学方位来看，升主动脉自左心室发出后向上右前方行进，随后在胸骨角平面向后下方弯曲形成主动脉弓。"
    "主动脉弓凸侧自右向左依次发出头臂干、左颈总动脉以及左锁骨下动脉三大主干血管，分别负责供应头部、颈部以及双上肢的动脉血液。"
    "头臂干向右上方斜行并进一步分叉为右颈总动脉与右锁骨下动脉，整体解剖层次清楚且标志结构准确可辨，可用于医学生局部解剖学教学与图谱对照学习。"
)

LONG_EVIDENCE = "画面中央可见红色弯曲血管主干向上方依次分出三条明显大动脉分支，管壁边缘轮廓及解剖结构标志线整体清晰可辨。"


def test_accept_generation_and_audit_validation():
    bad = {"supported": True, "knowledge_point": "基础医学", "image_evidence": LONG_EVIDENCE, "explanation": "太短了。"}
    with pytest.raises(Exception):
        vision_svc._accept_generation(bad, "基础医学", "结构图")

    ok = vision_svc._accept_generation(
        {
            "supported": True,
            "image_issue": "无",
            "knowledge_point": "主动脉弓三大分支走行",
            "image_evidence": LONG_EVIDENCE,
            "explanation": LONG_EXPLANATION,
        },
        "基础医学",
        "解剖示意图",
    )
    assert ok["discipline"] == "健康与医学"
    assert ok["subfield"] == "基础医学"
    assert ok["image_issue"] == ""
    assert "图像依据：" in ok["description"]

    aud_downgraded = vision_svc._accept_audit(
        {
            "passed": True,
            "blocking_issues": [{"category": "图文不符", "detail": "图中并未标记肺静脉"}],
            "summary": "发现细微错误",
            "fix_instruction": "删去肺静脉描述",
        }
    )
    assert aud_downgraded["passed"] is False
    assert len(aud_downgraded["blocking_issues"]) == 1


def test_pipeline_audit_fix_review_and_zip_roundtrip(isolated_env: Path, monkeypatch: pytest.MonkeyPatch):
    config.save_profile(
        "vision",
        config.VisionSettingsInput(
            base_url="https://api.example.com/v1",
            model="vision-test-v1",
            api_key="sk-test-secret-key",
        ),
    )
    site = create_site(SiteCreateInput(name="BioArt Lab", entry_url="https://bioart.example.org/", license="CC0", target_subject="基础医学"))
    site_id = site["id"]
    with db_session() as db:
        scope_id = db.query(SiteScope).filter(SiteScope.site_id == site_id).one().id
        db.add(CollectionRun(id="run-vis-1", site_id=site_id, trigger_kind="manual", status="running"))

    blob = make_textured_png(560, 420, seed=99)
    chk = inspect_image(blob)
    outcome, asset_id = ingest_item_bytes(
        site_id=site_id,
        scope_id=scope_id,
        run_id="run-vis-1",
        adapter_version=1,
        item={"image_url": "https://bioart.example.org/heart.png", "title": "Heart Diagram"},
        resolved_url="https://bioart.example.org/heart.png",
        blob=blob,
        check=chk,
        site_name="BioArt Lab",
        site_license="CC0",
        target_context={"subject": "基础医学", "topic": "循环系统"},
        auto_process_ai=False,
        seen_keys={"url:https://bioart.example.org/heart.png"},
    )
    assert outcome == "collected" and asset_id

    def _msg(payload_dict: dict) -> dict:
        return {"output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(payload_dict, ensure_ascii=False)}]}]}

    # Simulate LLM/VLM calls: screening -> gen draft 1 -> audit blocked -> fix gen 2 -> audit passed
    responses = [
        _msg({"relevance": "related", "reason": "清晰的心脏血管解剖图谱，结构标志完整", "subject": "基础医学", "image_type": "解剖示意图"}),
        _msg({"supported": True, "image_issue": "无", "knowledge_point": "主动脉弓分支初稿", "image_evidence": LONG_EVIDENCE, "explanation": LONG_EXPLANATION}),
        _msg({"passed": False, "blocking_issues": [{"category": "过度推理", "detail": "补充左侧冠状动脉描述需更保守"}], "summary": "有轻度外推", "fix_instruction": "聚焦图中直接可见的三条主动脉弓分支"}),
        _msg({"supported": True, "image_issue": "无", "knowledge_point": "主动脉弓三大分支解剖位置", "image_evidence": LONG_EVIDENCE, "explanation": LONG_EXPLANATION}),
        _msg({"passed": True, "blocking_issues": [], "summary": "图文高度一致，未发现阻断项", "fix_instruction": ""}),
    ]

    def fake_responses(*args, **kwargs):
        return responses.pop(0)

    monkeypatch.setattr(vision_svc, "_call_vision_responses", fake_responses)
    res = vision_svc.process_asset_pipeline(asset_id, mode="pipeline")
    assert res["ai_stage_state"] == "audit_passed"
    assert not responses  # All 5 mock calls consumed including 1 fix retry

    with db_session() as db:
        ann = db.get(AssetAnnotation, asset_id)
        assert ann is not None
        assert ann.knowledge_point == "主动脉弓三大分支解剖位置"
        assert ann.audit_status == "passed"
        assert ann.audit_attempts == 2

    # Human edit resets audit_status to pending when text changes; review approves & assigns to batch
    edited = edit_annotation(
        asset_id,
        AssetEditInput(
            discipline="健康与医学",
            subfield="基础医学",
            image_type="解剖示意图",
            knowledge_point="主动脉弓三大分支走行（已校订）",
            description=f"图像依据：{LONG_EVIDENCE}\n知识解析：{LONG_EXPLANATION}",
        ),
    )
    assert edited["audit_status"] == "pending"

    reviewed = review_asset(
        asset_id,
        AssetReviewInput(
            review_status="approved",
            reviewer="Dr. Lin",
            source_name="NIH BioArt",
            source_url="https://bioart.example.org/heart.png",
            license="CC0",
            license_verified=True,
        ),
    )
    assert reviewed["review_status"] == "approved"

    proj = create_project(ProjectInput(name="Medical Atlas Batch"))
    batch = create_delivery_batch(DeliveryBatchCreateInput(name="Cardiology Export #1", project_id=proj["id"], asset_ids=[asset_id]))

    zip_bytes = b"".join(export_delivery_zip_stream(batch["id"]))
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        assert "knowledge_points.csv" in zf.namelist()
        rows = list(csv.DictReader(io.StringIO(zf.read("knowledge_points.csv").decode("utf-8"))))
        assert len(rows) == 1
        assert list(rows[0].keys()) == ["id", "file", "discipline", "subfield", "image_type", "knowledge_point", "description"]
        assert rows[0]["knowledge_point"] == "主动脉弓三大分支走行（已校订）"
        assert rows[0]["file"] in zf.namelist()

    # Re-import fails with duplicate ID unless rewritten -> test with new ID fails on duplicate ID check as expected
    upload_dup = UploadFile(filename="export_roundtrip.zip", file=io.BytesIO(zip_bytes))
    with pytest.raises(BusinessError, match="已存在"):
        asyncio.run(import_dataset_zip(upload_dup))

    # Rewrite IDs to verify successful import into new batch
    mod_buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as src_zf, zipfile.ZipFile(mod_buf, "w", zipfile.ZIP_DEFLATED) as dst_zf:
        for name in src_zf.namelist():
            if name == "knowledge_points.csv":
                rows[0]["id"] = "imported-roundtrip-001"
                out_csv = io.StringIO(newline="")
                w = csv.DictWriter(out_csv, fieldnames=list(rows[0].keys()), lineterminator="\n")
                w.writeheader()
                w.writerows(rows)
                dst_zf.writestr(name, out_csv.getvalue().encode("utf-8"))
            else:
                dst_zf.writestr(name, src_zf.read(name))
    mod_buf.seek(0)
    imp = asyncio.run(import_dataset_zip(UploadFile(filename="roundtrip_new.zip", file=mod_buf)))
    assert imp["records"] == 1
    with db_session() as db:
        imp_asset = db.get(Asset, "imported-roundtrip-001")
        assert imp_asset is not None and imp_asset.quality == "review"  # Marked review because exact duplicate sha256 exists
