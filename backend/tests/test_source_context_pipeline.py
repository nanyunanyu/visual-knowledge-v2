"""Source-description persistence and prompt behavior across the full vision pipeline."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from app import prompts
from app.model_settings import Connection, ResolvedModel
from app.assets.quality import inspect_image
from app.assets.service import AssetEditInput, AssetFilters, edit_annotation, get_asset_detail, list_assets
from app.collection.ingest import ingest_item_bytes
from app.db import db_session, engine
from app.db.models import AiBatchItem, Asset, AssetAnnotation, AssetEvent, AssetSourceContext, CollectionRun, Site, SiteScope
from app.sites.service import SiteCreateInput, create_site
from app.source_context import build_asset_context
from app.vision import service as vision
from tests.conftest import make_textured_png

CAPTION = "SOURCE_CAPTION: 主动脉弓三大分支示意图。"
GENERATION = {
    "supported": True, "image_issue": "无", "knowledge_point": "主动脉弓三大分支的排列关系",
    "image_evidence": "画面中央可见红色弯曲血管主干向上方依次分出三条明显大动脉分支，管壁边缘轮廓及解剖结构标志线整体清晰可辨。",
    "explanation": (
        "图示清晰展示了人体心血管系统中的主动脉弓及其主要分支结构。"
        "从解剖学方位来看，升主动脉自左心室发出后向上右前方行进，随后在胸骨角平面向后下方弯曲形成主动脉弓。"
        "主动脉弓凸侧自右向左依次发出头臂干、左颈总动脉以及左锁骨下动脉三大主干血管，分别负责供应头部、颈部以及双上肢的动脉血液。"
        "头臂干向右上方斜行并进一步分叉为右颈总动脉与右锁骨下动脉，整体解剖层次清楚且标志结构准确可辨，可用于医学生局部解剖学教学与图谱对照学习。"
    ),
}


@pytest.fixture
def collected_asset(isolated_env: Path) -> str:
    site = create_site(SiteCreateInput(name="Source context test", entry_url="https://source.example.org/", target_subject="基础医学"))
    with db_session() as db:
        scope_id = db.query(SiteScope).filter(SiteScope.site_id == site["id"]).one().id
        db.add(CollectionRun(id="source-context-run", site_id=site["id"], trigger_kind="manual", status="running"))
    blob = make_textured_png(seed=301)
    outcome, asset_id = ingest_item_bytes(
        site_id=site["id"], scope_id=scope_id, run_id="source-context-run", adapter_version=1,
        item={
            "image_url": "https://source.example.org/image.png", "page_url": "https://source.example.org/item/1",
            "description": CAPTION,
            "description_meta": {"source_kind": "figcaption", "match_method": "same_figure", "confidence": "high"},
        },
        resolved_url="https://source.example.org/image.png", blob=blob, check=inspect_image(blob),
        site_name="Source context test", site_license="CC0", target_context={"subject": "基础医学"},
        auto_process_ai=False, seen_keys=set(),
    )
    assert outcome == "collected" and asset_id
    return asset_id


def _mock_models(monkeypatch: pytest.MonkeyPatch, replies: list[dict]) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(vision, "_vision_model_settings", lambda: ResolvedModel(Connection("test-vision", "Test vision", "https://example.org/v1", "key"), "vision", "high"))
    monkeypatch.setattr(vision, "_audit_model_settings", lambda: ResolvedModel(Connection("test-audit", "Test audit", "https://example.org/v1", "key"), "audit", "low"))
    # Existing customized templates may omit the context_label placeholder.
    monkeypatch.setattr(prompts, "stored_overrides", lambda: {
        key: "CUSTOM_TEMPLATE" for key in ("vision_recognition", "vision_generation", "vision_audit")
    })

    def call(*args, **kwargs):
        calls.append((args[4], args[5]))
        return {"output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(replies.pop(0), ensure_ascii=False)}]}]}

    monkeypatch.setattr(vision, "_call_vision_responses", call)
    return calls


def _screen(status: str) -> dict:
    return {
        "relevance": "related", "reason": "图中血管结构和三处分支清晰可辨", "subject": "基础医学", "image_type": "解剖示意图",
        "source_description_status": status, "source_description_reason": "逐图对应" if status != "rejected" else "说明与本图不对应",
    }


def _audit(passed: bool) -> dict:
    return {
        "passed": passed, "blocking_issues": [] if passed else [{"category": "过度推理", "detail": "请聚焦图中结构"}],
        "summary": "通过" if passed else "需修正", "fix_instruction": "",
    }


def test_ingestion_and_legacy_context_serialization(collected_asset: str) -> None:
    detail = get_asset_detail(collected_asset)
    assert detail["raw_description"] == CAPTION
    assert detail["source_context"]["raw_description"] == CAPTION
    assert detail["source_context"]["source_url"] == "https://source.example.org/item/1"
    assert detail["source_context"]["status"] == "unassessed"
    assert list_assets(AssetFilters())["items"][0]["source_context"]["confidence"] == "high"
    with db_session() as db:
        db.delete(db.get(AssetSourceContext, collected_asset))
    detail = get_asset_detail(collected_asset)
    assert detail["source_context"]["status"] == "unassessed"
    with db_session() as db:
        assert build_asset_context(db.get(Asset, collected_asset))["source_description"] == CAPTION


def test_legacy_no_issue_reports_hidden_in_detail_and_list(collected_asset: str) -> None:
    for issue, expected in [
        ("未见影响核心电路辨认的明显错误。", ""),
        ("无明显标注或连线错误。", ""),
        ("未见明显绘图错误；R1未标注具体阻值，因此不能据图计算数值时间常数。", ""),
        ("未发现明显错误。", ""),
        ("R2 阻值标注错误，应为 100 Ω。", "R2 阻值标注错误，应为 100 Ω。"),
        ("未见明显错误，但 R2 的单位标错。", "未见明显错误，但 R2 的单位标错。"),
    ]:
        with db_session() as db:
            db.get(AssetAnnotation, collected_asset).image_issue = issue
        assert get_asset_detail(collected_asset)["image_issue"] == expected
        assert list_assets(AssetFilters())["items"][0]["image_issue"] == expected
        with db_session() as db:
            assert db.get(AssetAnnotation, collected_asset).image_issue == issue


def test_screening_rejection_withholds_text_in_generation_and_audit(collected_asset: str, monkeypatch: pytest.MonkeyPatch) -> None:
    replies = [_screen("rejected"), {**GENERATION, "source_description_status": "helpful"}, _audit(True)]
    calls = _mock_models(monkeypatch, replies)
    assert vision.process_asset_pipeline(collected_asset)["ai_stage_state"] == "audit_passed"
    assert CAPTION in calls[0][1]
    assert all(CAPTION not in prompt for _, prompt in calls[1:])
    context = get_asset_detail(collected_asset)["source_context"]
    assert context["status"] == "rejected"
    assert context["reason"] == "说明与本图不对应"
    assert context["prompt_injected"] is False
    assert context["last_prompt_injected_at"] is not None
    assert not replies


def test_screening_reclassifies_valid_cross_major_subject(collected_asset: str, monkeypatch: pytest.MonkeyPatch) -> None:
    screen = {**_screen("helpful"), "subject": "生物学", "reason": "图中植物组织结构和细胞排列清晰可辨"}
    replies = [screen, {**GENERATION, "source_description_status": "helpful"}, _audit(True)]
    calls = _mock_models(monkeypatch, replies)

    result = vision.process_asset_pipeline(collected_asset)

    assert result["ai_stage_state"] == "audit_passed"
    detail = get_asset_detail(collected_asset)
    assert detail["subfield"] == "生物学"
    assert detail["discipline"] == "科学"
    assert "优先于上文冲突规则" in calls[0][1]
    assert calls[1][0] == "知识点生成"
    assert not replies


def test_fix_evaluation_is_saved_and_audit_ignores_rejected_source(collected_asset: str, monkeypatch: pytest.MonkeyPatch) -> None:
    replies = [
        _screen("helpful"), {**GENERATION, "source_description_status": "limited"}, _audit(False),
        {**GENERATION, "source_description_status": "rejected", "source_description_reason": "修正时发现对应关系不可靠"}, _audit(True),
    ]
    calls = _mock_models(monkeypatch, replies)
    assert vision.process_asset_pipeline(collected_asset)["ai_stage_state"] == "audit_passed"
    assert [action for action, _ in calls] == ["视觉初筛", "知识点生成", "模型审核", "知识点修正", "模型审核"]
    assert all(CAPTION in prompt for _, prompt in calls[:4])
    assert CAPTION not in calls[4][1]
    context = get_asset_detail(collected_asset)["source_context"]
    assert context["status"] == "rejected"
    assert context["prompt_injected"] is True  # Sent during the fix, then rejected by the model.
    assert context["reason"] == "修正时发现对应关系不可靠"
    assert not replies


def test_unsupported_image_keeps_source_assessment_without_generating(collected_asset: str, monkeypatch: pytest.MonkeyPatch) -> None:
    replies = [_screen("helpful"), {"supported": False, "reason": "图片关键结构模糊", "source_description_status": "limited"}]
    _mock_models(monkeypatch, replies)
    result = vision.process_asset_pipeline(collected_asset)
    assert result["ai_stage_state"] == "uncertain"
    detail = get_asset_detail(collected_asset)
    assert detail["knowledge_point"] == "待生成"
    assert detail["source_context"]["status"] == "limited"
    assert detail["source_context"]["prompt_injected"] is True
    assert not replies


def test_generate_mode_uses_historical_description(collected_asset: str, monkeypatch: pytest.MonkeyPatch) -> None:
    with db_session() as db:
        db.delete(db.get(AssetSourceContext, collected_asset))
    replies = [{**GENERATION, "source_description_status": "helpful"}, _audit(True)]
    calls = _mock_models(monkeypatch, replies)
    assert vision.process_asset_pipeline(collected_asset, mode="generate")["ai_stage_state"] == "audit_passed"
    assert CAPTION in calls[0][1]
    assert get_asset_detail(collected_asset)["source_context"]["status"] == "helpful"
    assert not replies


def test_expansion_retry_does_not_reintroduce_rejected_description(collected_asset: str, monkeypatch: pytest.MonkeyPatch) -> None:
    replies = [
        _screen("helpful"), {**GENERATION, "explanation": "太短了。", "source_description_status": "rejected"},
        {**GENERATION, "source_description_status": "helpful"}, _audit(True),
    ]
    calls = _mock_models(monkeypatch, replies)
    assert vision.process_asset_pipeline(collected_asset)["ai_stage_state"] == "audit_passed"
    assert all(CAPTION in prompt for _, prompt in calls[:2])
    assert all(CAPTION not in prompt for _, prompt in calls[2:])
    assert get_asset_detail(collected_asset)["source_context"]["status"] == "rejected"
    assert not replies


def test_migration_roundtrip_preserves_assets_and_legacy_descriptions(collected_asset: str) -> None:
    backend = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend / "migrations"))
    with engine().begin() as conn:
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0005_cached_token_billing")
        assert conn.scalar(text("SELECT to_regclass('asset_source_contexts')")) is None
        assert conn.scalar(text("SELECT raw_description FROM assets WHERE id = :id"), {"id": collected_asset}) == CAPTION
        command.upgrade(cfg, "head")
        assert conn.scalar(text("SELECT count(*) FROM asset_source_contexts")) == 0
    assert get_asset_detail(collected_asset)["source_context"]["status"] == "unassessed"


def _mock_default_prompt_models(monkeypatch: pytest.MonkeyPatch, replies: list[dict]) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(vision, "_vision_model_settings", lambda: ResolvedModel(Connection("test-vision", "Test vision", "https://example.org/v1", "key"), "vision", "high"))
    monkeypatch.setattr(vision, "_audit_model_settings", lambda: ResolvedModel(Connection("test-audit", "Test audit", "https://example.org/v1", "key"), "audit", "low"))
    monkeypatch.setattr(prompts, "stored_overrides", lambda: {})

    def call(*args, **kwargs):
        calls.append((args[4], args[5]))
        return {"output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(replies.pop(0), ensure_ascii=False)}]}]}

    monkeypatch.setattr(vision, "_call_vision_responses", call)
    return calls


def _create_target_asset(site_subject: str, *, topic: str = "", seed: int = 401) -> tuple[str, str]:
    site = create_site(SiteCreateInput(name=f"Site-{seed}", entry_url=f"https://site-{seed}.example.org/", target_subject=site_subject))
    with db_session() as db:
        scope_id = db.query(SiteScope).filter(SiteScope.site_id == site["id"]).one().id
        db.add(CollectionRun(id=f"run-{seed}", site_id=site["id"], trigger_kind="manual", status="running"))
    blob = make_textured_png(seed=seed)
    outcome, asset_id = ingest_item_bytes(
        site_id=site["id"], scope_id=scope_id, run_id=f"run-{seed}", adapter_version=1,
        item={"image_url": f"https://site-{seed}.example.org/img.png", "page_url": f"https://site-{seed}.example.org/1"},
        resolved_url=f"https://site-{seed}.example.org/img.png", blob=blob, check=inspect_image(blob),
        site_name=f"Site-{seed}", site_license="CC0", target_context={"subject": site_subject, "topic": topic},
        auto_process_ai=False, seen_keys=set(),
    )
    assert outcome == "collected" and asset_id
    return site["id"], asset_id


def test_cross_subject_fallback_retry_and_context_isolation(isolated_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    site_id, asset_id = _create_target_asset("化学", topic="有机化学", seed=401)
    replies = [
        {
            "relevance": "unrelated",
            "reason": "图中可辨认出弦的波峰、波谷以及振幅和频率调节项，所示知识点是物理学中的弦上横波。图中没有化学结构或反应数据，不能据此解释具体的化学知识点。",
            "subject": "",
            "image_type": "",
            "source_description_status": "missing",
            "source_description_reason": "无说明",
        },
        {
            "relevance": "related",
            "reason": "图中可辨认出弦上横波的波峰、波谷、振幅和频率滑块，属于物理学机械波内容",
            "subject": "物理学",
            "image_type": "物理仿真示意图",
            "source_description_status": "missing",
            "source_description_reason": "无说明",
        },
        {**GENERATION, "knowledge_point": "弦上横波波长与频率关系", "source_description_status": "missing"},
        _audit(True),
    ]
    calls = _mock_default_prompt_models(monkeypatch, replies)

    result = vision.process_asset_pipeline(asset_id)

    assert result["ai_stage_state"] == "audit_passed"
    assert [action for action, _ in calls] == ["视觉初筛", "视觉初筛", "知识点生成", "模型审核"]
    # Pass 2 strips preset subject/topic and injects unbiased retry guidance.
    assert "有机化学" in calls[0][1]
    assert "有机化学" not in calls[1][1]
    assert prompts.VISION_RECOGNITION_UNBIASED_RETRY_NOTE in calls[1][1]
    # Generation and audit see corrected subject without conflicting preset topic.
    assert '"subject": "物理学"' in calls[2][1] and "有机化学" not in calls[2][1]
    assert '"subject": "物理学"' in calls[3][1] and "有机化学" not in calls[3][1]

    detail = get_asset_detail(asset_id)
    assert detail["discipline"] == "科学"
    assert detail["subfield"] == "物理学"
    assert any(ev["action"] == "ai_subject_corrected" and "化学 → 物理学（无偏置复筛确认）" in ev["detail"] for ev in detail["events"])
    with db_session() as db:
        site = db.get(Site, site_id)
        assert site is not None and site.filtered_vision_count == 0
    assert not replies


def test_non_academic_unrelated_skips_fallback_and_count_adjusts_on_rerun(isolated_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    site_id, asset_id = _create_target_asset("基础医学", seed=402)
    decorative_reply = {
        "relevance": "unrelated",
        "reason": "图中仅有一个无标注的抽象椭圆形色块，缺少可辨的专业结构、符号或关系，无法支撑具体知识点。",
        "subject": "",
        "image_type": "",
        "off_target_subject": False,
        "source_description_status": "missing",
        "source_description_reason": "无说明",
    }
    calls = _mock_default_prompt_models(monkeypatch, [dict(decorative_reply), dict(decorative_reply)])

    res1 = vision.process_asset_pipeline(asset_id)
    assert res1["ai_stage_state"] == "unrelated"
    assert len(calls) == 1
    with db_session() as db:
        assert db.get(Site, site_id).filtered_vision_count == 1

    # Rerunning and remaining unrelated must not double-count filtered_vision_count.
    res2 = vision.process_asset_pipeline(asset_id)
    assert res2["ai_stage_state"] == "unrelated"
    assert len(calls) == 2
    with db_session() as db:
        assert db.get(Site, site_id).filtered_vision_count == 1

    # Later succeeding on rerun decrements filtered_vision_count back to 0.
    replies_success = [
        {
            "relevance": "related",
            "reason": "图中可见细胞器结构与清晰标注",
            "subject": "生物学",
            "image_type": "显微结构图",
            "source_description_status": "missing",
            "source_description_reason": "无说明",
        },
        {**GENERATION, "source_description_status": "missing"},
        _audit(True),
    ]
    _mock_default_prompt_models(monkeypatch, replies_success)
    res3 = vision.process_asset_pipeline(asset_id)
    assert res3["ai_stage_state"] == "audit_passed"
    with db_session() as db:
        assert db.get(Site, site_id).filtered_vision_count == 0


def test_human_edited_asset_preserves_classification_during_cross_subject_screening(isolated_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, asset_id = _create_target_asset("化学", seed=403)
    edit_annotation(
        asset_id,
        AssetEditInput(
            discipline="科学",
            subfield="化学",
            image_type="反应图",
            knowledge_point="人工校订知识点",
            description=f"图像依据：{GENERATION['image_evidence']}\n知识解析：{GENERATION['explanation']}",
        ),
    )
    replies = [
        {
            "relevance": "related",
            "reason": "图中实为物理电路回路图，具备欧姆定律数值标注",
            "subject": "物理学",
            "image_type": "电路示意图",
            "source_description_status": "missing",
            "source_description_reason": "无说明",
        },
        {**GENERATION, "knowledge_point": "闭合电路欧姆定律", "source_description_status": "missing"},
        _audit(True),
    ]
    _mock_default_prompt_models(monkeypatch, replies)

    res = vision.process_asset_pipeline(asset_id)
    assert res["applied"] is False
    detail = get_asset_detail(asset_id)
    assert detail["subfield"] == "化学"
    assert detail["knowledge_point"] == "人工校订知识点"
    assert detail["suggestion"]["subfield"] == "物理学"
    assert any(ev["action"] == "ai_subject_corrected" and "初筛建议纠正学科：化学 → 物理学" in ev["detail"] for ev in detail["events"])


def test_stateless_analyze_image_bytes_fallback_and_bulk_filters(isolated_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    replies = [
        {
            "relevance": "unrelated",
            "reason": "图中展示斜面受力平衡，不符合目标学科化学",
            "subject": "",
            "image_type": "",
            "off_target_subject": True,
        },
        {
            "relevance": "related",
            "reason": "图中展示斜面摩擦力与重力分力平衡，属于物理学力学",
            "subject": "物理学",
            "image_type": "力学示意图",
        },
        {**GENERATION, "knowledge_point": "斜面受力平衡分析"},
        _audit(True),
    ]
    calls = _mock_default_prompt_models(monkeypatch, replies)
    blob = make_textured_png(seed=404)
    out = vision.analyze_image_bytes(blob, filename="inclined_plane.png", target_subject="化学")

    assert out["supported"] is True
    assert out["discipline"] == "科学"
    assert out["subfield"] == "物理学"
    assert [action for action, _ in calls] == ["视觉初筛", "视觉初筛", "知识点生成", "模型审核"]
    assert '"subject": "化学"' in calls[0][1]
    assert '"subject": "化学"' not in calls[1][1]
    assert '"subject": "物理学"' in calls[2][1]

    # Verify subfield & failed bulk filter selection in submit_bulk_ai
    _, asset_unrel = _create_target_asset("化学", seed=405)
    _, asset_fail = _create_target_asset("物理学", seed=406)
    with db_session() as db:
        db.get(AssetAnnotation, asset_unrel).ai_stage_state = "unrelated"
        db.get(AssetAnnotation, asset_fail).ai_stage_state = "recognition_failed"
    monkeypatch.setattr(vision.jobs, "submit", lambda *a, **kw: "job-test")
    b1 = vision.submit_bulk_ai(vision.AiBatchInput(mode="pipeline", subfield="化学", ai_stage_state="unrelated"))
    assert b1["total"] == 1
    with db_session() as db:
        assert db.query(AiBatchItem).filter_by(batch_id=b1["ai_batch_id"], asset_id=asset_unrel).one().status == "queued"
    b2 = vision.submit_bulk_ai(vision.AiBatchInput(mode="pipeline", subfield="物理学", ai_stage_state="failed"))
    assert b2["total"] == 1
    with db_session() as db:
        assert db.query(AiBatchItem).filter_by(batch_id=b2["ai_batch_id"], asset_id=asset_fail).one().status == "queued"
