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
from fastapi.testclient import TestClient

from app import config, prompts
from app.model_settings import Connection, ResolvedModel
from app.main import app
from app.assets.export import export_delivery_zip_stream
from app.assets.quality import inspect_image
from app.assets.service import (
    AssetEditInput,
    AssetMetadataInput,
    AssetReviewInput,
    edit_annotation,
    review_asset,
    update_asset_metadata,
)
from app.batches.service import DeliveryBatchCreateInput, ProjectInput, create_delivery_batch, create_project, import_dataset_zip
from app.collection.ingest import ingest_item_bytes
from app.db import db_session
from app.db.models import Asset, AssetAnnotation, CollectionRun, Site, SiteScope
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


@pytest.mark.parametrize("issue, expected", [
    ("未见影响核心电路辨认的明显错误。", ""),
    ("未发现明显错误。", ""),
    ("R2 阻值标注错误，应为 100 Ω。", "R2 阻值标注错误，应为 100 Ω。"),
])
def test_generation_normalizes_image_issue(issue: str, expected: str):
    accepted = vision_svc._accept_generation(
        {"supported": True, "image_issue": issue, "knowledge_point": "主动脉弓三大分支走行",
         "image_evidence": LONG_EVIDENCE, "explanation": LONG_EXPLANATION},
        "基础医学", "解剖示意图",
    )
    assert accepted["image_issue"] == expected


def test_pipeline_audit_connection_failure_clears_running_state(isolated_env: Path, monkeypatch: pytest.MonkeyPatch):
    site = create_site(SiteCreateInput(name="Audit Failure Lab", entry_url="https://audit.example.org/", license="CC0"))
    with db_session() as db:
        scope_id = db.query(SiteScope).filter(SiteScope.site_id == site["id"]).one().id
        db.add(CollectionRun(id="run-audit-failure", site_id=site["id"], trigger_kind="manual", status="running"))
    blob = make_textured_png(560, 420, seed=198)
    outcome, asset_id = ingest_item_bytes(
        site_id=site["id"],
        scope_id=scope_id,
        run_id="run-audit-failure",
        adapter_version=1,
        item={"image_url": "https://audit.example.org/image.png", "title": "Audit failure image"},
        resolved_url="https://audit.example.org/image.png",
        blob=blob,
        check=inspect_image(blob),
        site_name="Audit Failure Lab",
        site_license="CC0",
        target_context={"subject": "基础医学", "topic": "解剖学"},
        auto_process_ai=False,
        seen_keys={"url:https://audit.example.org/image.png"},
    )
    assert outcome == "collected" and asset_id
    monkeypatch.setattr(vision_svc, "_vision_model_settings", lambda: ResolvedModel(Connection("test-vision", "Test vision", "https://example.org/v1", "key"), "vision", "high"))
    monkeypatch.setattr(vision_svc, "_audit_model_settings", lambda: ResolvedModel(Connection("test-audit", "Test audit", "https://example.org/v1", "key"), "audit", "low"))
    monkeypatch.setattr(
        vision_svc,
        "_run_screening",
        lambda *args: {"relevance": "related", "reason": "可识别医学图像", "subject": "基础医学", "image_type": "解剖示意图"},
    )
    monkeypatch.setattr(
        vision_svc,
        "_run_generation",
        lambda *args, **kwargs: {
            "discipline": "健康与医学",
            "subfield": "基础医学",
            "image_type": "解剖示意图",
            "knowledge_point": "解剖结构识别",
            "description": "知识点解析内容足够长。" * 30,
            "image_issue": "",
        },
    )

    def fail_audit(*args, **kwargs):
        raise BusinessError(502, "模型连接中断")

    monkeypatch.setattr(vision_svc, "_run_audit", fail_audit)
    with pytest.raises(BusinessError, match="模型连接中断"):
        vision_svc.process_asset_pipeline(asset_id, mode="pipeline", job_id="batch-job")
    with db_session() as db:
        ann = db.get(AssetAnnotation, asset_id)
        assert ann is not None
        assert ann.ai_stage_state == "audit_failed"
        assert ann.audit_status == "failed"
        assert ann.active_job_id is None
        assert "连接中断" in ann.ai_error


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

    # Human edit resets audit_status to pending when text changes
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

    # Provenance & quality can be updated independently via metadata endpoint without manual review
    meta_updated = update_asset_metadata(
        asset_id,
        AssetMetadataInput(
            source_name="NIH BioArt",
            source_url="https://bioart.example.org/heart.png",
            license="CC0",
            license_verified=True,
        ),
    )
    assert meta_updated["source_name"] == "NIH BioArt"
    assert meta_updated["license_verified"] is True

    # Legacy review endpoint still remains backward-compatible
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

    # Export requires quality=pass AND audit_status=passed (manual review alone is insufficient)
    with pytest.raises(BusinessError, match="模型审核"):
        b"".join(export_delivery_zip_stream(batch["id"]))

    # Re-run audit after human edit so audit_status becomes passed
    monkeypatch.setattr(
        vision_svc,
        "_call_vision_responses",
        lambda *a, **kw: _msg({"passed": True, "blocking_issues": [], "summary": "校订后审核通过", "fix_instruction": ""}),
    )
    audit_res = vision_svc.process_asset_pipeline(asset_id, mode="audit")
    assert audit_res["audit_status"] == "passed"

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


def test_generation_rejects_unsuitable_image_as_uncertain(isolated_env: Path, monkeypatch: pytest.MonkeyPatch):
    rendered = prompts.render_prompt(
        "vision_generation",
        {"classification": '{"学科":"建筑与工程","图像类型":"建筑外观照"}', "context_label": "{}"},
    )
    assert "风景照" in rendered
    assert "建筑外观照" in rendered
    assert "不清晰" in rendered
    assert "无法有效识别" in rendered
    assert "不足以生成知识点" in rendered
    assert "supported=false" in rendered

    rec_rendered = prompts.render_prompt(
        "vision_recognition",
        {"subjects": "建筑与工程", "context_label": "{}"},
    )
    assert "不清晰" in rec_rendered
    assert "无法有效识别" in rec_rendered

    with pytest.raises(vision_svc._UnsupportedImage) as exc_info:
        vision_svc._accept_generation(
            {"supported": False, "image_issue": "无", "knowledge_point": "", "image_evidence": "", "explanation": "", "reason": "普通建筑外观照缺乏专业构造细节"},
            "建筑与工程",
            "建筑外观照",
        )
    assert "普通建筑外观照缺乏专业构造细节" in exc_info.value.reason

    config.save_profile(
        "vision",
        config.VisionSettingsInput(
            base_url="https://api.example.com/v1",
            model="vision-test-v1",
            api_key="sk-test-secret-key",
        ),
    )
    site = create_site(SiteCreateInput(name="Arch Gallery", entry_url="https://arch.example.org/", license="CC0", target_subject="建筑与工程"))
    site_id = site["id"]
    with db_session() as db:
        scope_id = db.query(SiteScope).filter(SiteScope.site_id == site_id).one().id
        db.add(CollectionRun(id="run-arch-1", site_id=site_id, trigger_kind="manual", status="running"))

    def _msg(payload_dict: dict) -> dict:
        return {"output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(payload_dict, ensure_ascii=False)}]}]}

    # Case 1: Screening passes as related, then generation judges it insufficient (supported=false)
    blob1 = make_textured_png(560, 420, seed=101)
    _, asset1 = ingest_item_bytes(
        site_id=site_id,
        scope_id=scope_id,
        run_id="run-arch-1",
        adapter_version=1,
        item={"image_url": "https://arch.example.org/facade.png", "title": "Building Exterior"},
        resolved_url="https://arch.example.org/facade.png",
        blob=blob1,
        check=inspect_image(blob1),
        site_name="Arch Gallery",
        site_license="CC0",
        target_context={"subject": "建筑与工程"},
        auto_process_ai=False,
        seen_keys={"url:https://arch.example.org/facade.png"},
    )
    assert asset1
    calls_1 = [
        _msg({"relevance": "related", "reason": "建筑工程相关实景图片，需要进一步判断结构细节", "subject": "建筑与工程", "image_type": "建筑外观照"}),
        _msg({"supported": False, "image_issue": "无", "knowledge_point": "", "image_evidence": "", "explanation": "", "reason": "该图为普通建筑外观照，缺乏结构剖面或构造标注，不足以生成知识点"}),
    ]
    monkeypatch.setattr(vision_svc, "_call_vision_responses", lambda *a, **kw: calls_1.pop(0))
    res1 = vision_svc.process_asset_pipeline(asset1, mode="pipeline")
    assert res1["ai_stage_state"] == "uncertain"
    assert not calls_1
    with db_session() as db:
        ann1 = db.get(AssetAnnotation, asset1)
        site_row = db.get(Site, site_id)
        assert ann1 is not None
        assert ann1.ai_stage_state == "uncertain"
        assert "建筑外观照" in ann1.ai_reason
        assert ann1.ai_error == ""
        assert ann1.knowledge_point == "待生成"
        assert ann1.subfield == "待分类"
        assert site_row is not None and site_row.filtered_vision_count == 1

    # Case 2: Audit blocks draft, then audit_fix concludes supported=false
    blob2 = make_textured_png(560, 420, seed=102)
    _, asset2 = ingest_item_bytes(
        site_id=site_id,
        scope_id=scope_id,
        run_id="run-arch-1",
        adapter_version=1,
        item={"image_url": "https://arch.example.org/scenery.png", "title": "Mountain Landscape"},
        resolved_url="https://arch.example.org/scenery.png",
        blob=blob2,
        check=inspect_image(blob2),
        site_name="Arch Gallery",
        site_license="CC0",
        target_context={"subject": "地理学"},
        auto_process_ai=False,
        seen_keys={"url:https://arch.example.org/scenery.png"},
    )
    assert asset2
    calls_2 = [
        _msg({"relevance": "related", "reason": "地理地貌相关景观图片，需要进一步核验细节", "subject": "地理学", "image_type": "风景照"}),
        _msg({"supported": True, "image_issue": "无", "knowledge_point": "山地地貌演化特征", "image_evidence": LONG_EVIDENCE, "explanation": LONG_EXPLANATION}),
        _msg({"passed": False, "blocking_issues": [{"category": "图像不可用", "detail": "普通风景照无法推出具体地貌规律"}], "summary": "画面仅展示普通风景", "fix_instruction": "若无客观依据请判定不足以生成"}),
        _msg({"supported": False, "image_issue": "无", "knowledge_point": "", "image_evidence": "", "explanation": "", "reason": "该图为普通风景照，缺乏可检验的地质或地理标注，不足以生成知识点"}),
    ]
    monkeypatch.setattr(vision_svc, "_call_vision_responses", lambda *a, **kw: calls_2.pop(0))
    res2 = vision_svc.process_asset_pipeline(asset2, mode="pipeline")
    assert res2["ai_stage_state"] == "uncertain"
    assert not calls_2
    with db_session() as db:
        ann2 = db.get(AssetAnnotation, asset2)
        site_row = db.get(Site, site_id)
        assert ann2 is not None
        assert ann2.ai_stage_state == "uncertain"
        assert "风景照" in ann2.ai_reason
        assert ann2.knowledge_point == "待生成"
        assert ann2.description == ""
        assert site_row is not None and site_row.filtered_vision_count == 2


def test_stateless_analyze_image_endpoint(isolated_env: Path, monkeypatch: pytest.MonkeyPatch):
    config.save_profile(
        "vision",
        config.VisionSettingsInput(
            base_url="https://api.example.com/v1",
            model="vision-test-v1",
            api_key="sk-test-secret-key",
        ),
    )

    def _msg(payload_dict: dict) -> dict:
        return {"output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(payload_dict, ensure_ascii=False)}]}]}

    calls = [
        _msg({"relevance": "related", "reason": "清晰的心脏血管解剖图谱，结构标志完整", "subject": "基础医学", "image_type": "解剖示意图"}),
        _msg({"supported": True, "image_issue": "无", "knowledge_point": "主动脉弓三大分支解剖位置", "image_evidence": LONG_EVIDENCE, "explanation": LONG_EXPLANATION}),
        _msg({"passed": True, "blocking_issues": [], "summary": "图文高度一致", "fix_instruction": ""}),
    ]
    monkeypatch.setattr(vision_svc, "_call_vision_responses", lambda *a, **kw: calls.pop(0))

    client = TestClient(app)
    blob = make_textured_png(560, 420, seed=77)
    r = client.post(
        "/api/v1/vision/analyze-image",
        files={"file": ("heart_arch.png", blob, "image/png")},
        data={"mode": "pipeline"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["supported"] is True
    assert body["file"] == "heart_arch.png"
    assert len(body["id"]) == 16
    assert body["discipline"] == "健康与医学"
    assert body["subfield"] == "基础医学"
    assert body["image_type"] == "解剖示意图"
    assert body["knowledge_point"] == "主动脉弓三大分支解剖位置"
    assert body["audit_status"] == "passed"
    assert not calls

    # Optional token protection
    monkeypatch.setenv("VISION_ANALYZE_TOKEN", "secret-vision-token")
    r_unauth = client.post(
        "/api/v1/vision/analyze-image",
        files={"file": ("heart_arch.png", blob, "image/png")},
        data={"mode": "audit", "discipline": "健康与医学", "subfield": "基础医学", "knowledge_point": "测试知识点", "description": LONG_EXPLANATION},
    )
    assert r_unauth.status_code == 401

    monkeypatch.setattr(
        vision_svc,
        "_call_vision_responses",
        lambda *a, **kw: _msg({"passed": True, "blocking_issues": [], "summary": "审核通过", "fix_instruction": ""}),
    )
    r_auth = client.post(
        "/api/v1/vision/analyze-image",
        headers={"X-Vision-Token": "secret-vision-token"},
        files={"file": ("heart_arch.png", blob, "image/png")},
        data={"mode": "audit", "discipline": "健康与医学", "subfield": "基础医学", "knowledge_point": "测试知识点", "description": LONG_EXPLANATION},
    )
    assert r_auth.status_code == 200
    assert r_auth.json()["audit_status"] == "passed"
