"""Errata filtering must hide negative reports and preserve concrete errors."""
import pytest

from app import prompts
from app.image_issues import normalize_image_issue


@pytest.mark.parametrize("issue", [
    None, False, "", " \n", "无", "没有", "正常。", "NONE", "N/A", "null",
    "无明显错误", "未发现错误。", "未发现明显的错误。", "图中未见明显错误。",
    "未见影响核心电路辨认的明显错误。", "未发现影响知识点理解的明显错误。",
    "未发现错误。无明显问题。", "No errors found.",
])
def test_no_issue_reports_are_empty(issue):
    assert normalize_image_issue(issue) == ""


@pytest.mark.parametrize("issue", [
    "R2 阻值标注错误，应为 100 Ω。",
    "未见明显错误，但 R2 的阻值应为 100 Ω。",
    "未发现错误。补充：R2 的单位标成了 kΩ，应为 Ω。",
    "核心电路无错误，局部引脚编号标反。",
    "不能确认有无标注错误，需核对 R2。",
])
def test_concrete_mixed_and_uncertain_reports_are_preserved(issue):
    assert normalize_image_issue(issue) == issue


@pytest.mark.parametrize("key", ["vision_generation", "vision_expansion", "vision_audit_fix"])
@pytest.mark.parametrize("custom", [False, True])
def test_empty_issue_policy_also_applies_to_custom_prompts(key, custom):
    overrides = {key: '旧提示词：image_issue 填写“无或具体图片错误说明”。'} if custom else {}
    rendered = prompts.render_prompt(key, overrides=overrides)
    assert 'image_issue 必须返回空字符串 ""' in rendered
    assert "仅在确认原图存在具体错误时" in rendered
