"""Errata filtering must hide negative reports and preserve concrete errors."""
import pytest

from app import prompts
from app.image_issues import normalize_image_issue


@pytest.mark.parametrize("issue", [
    None, False, "", " \n", "无", "没有", "正常。", "NONE", "N/A", "null",
    "无明显错误", "未发现错误。", "未发现明显的错误。", "图中未见明显错误。",
    "未见影响核心电路辨认的明显错误。", "未发现影响知识点理解的明显错误。",
    "未发现错误。无明显问题。", "No errors found.",
    "无明显标注或连线错误。", "无明显图片错误。",
    "无可确认的图片错误；图中未标注误差范围，因此不据此断言两条曲线在每一时刻数值完全一致。",
    "无可确认的图示错误。左侧控制面板的部分文字和数值不够清晰，不作为推导依据。",
    "未见可辨认的局部标注错误；图中未标出坐标轴单位或物理量单位，因此不据此解释轨迹的定量尺度。",
    "未见影响判断的清晰度问题或可辨识标注错误。",
    "未见影响读图或核心结论的明显错误。",
    "未见明显可辨的标注或绘制错误。",
    "未见明显图像错误；图中未标注电荷正负和数值，不能据此作定量判断。",
    "未见明显绘图错误；R1未标注具体阻值，因此不能据图计算数值时间常数。",
    "未发现影响核心判读的清晰度问题、明显标注错误或结构性矛盾；图中部分细小引脚编号较小，但不影响行列矩阵与二极管连接关系的识别。",
    "图中界面文字及箭头旁的细小字符难以清晰辨认，但圆盘的同心结构、径向线与绿色箭头的方向关系可辨，未发现影响该知识点的明确绘图错误。",
    "无；J1 USB-C 接口及其附近部分引脚被红色叉线标出，因此不据此判断其装配或工作状态，也不将其作为桥接关系的依据。",
])
def test_no_issue_reports_are_empty(issue):
    assert normalize_image_issue(issue) == ""


@pytest.mark.parametrize("issue", [
    "R2 阻值标注错误，应为 100 Ω。",
    "未见明显错误，但 R2 的阻值应为 100 Ω。",
    "未发现错误。补充：R2 的单位标成了 kΩ，应为 Ω。",
    "核心电路无错误，局部引脚编号标反。",
    "不能确认有无标注错误，需核对 R2。",
    "无明显标注或连线错误，但 R2 的单位标错。",
    "无明显图片错误；右下角角度数值与斜面标注不一致。",
    "未见明显绘图错误；图中未标注必要参数，无法推出知识点。",
    "R1未标注具体阻值，因此不能据图计算数值时间常数。",
    "右下角型号标注与 U2 器件标注不一致。",
    "运放上方文字与 PWR_FLAG 标记存在局部重叠，但不影响滤波网络的辨认。",
    "图像分辨率较低，界面文字、符号和参数难以辨认。",
    "无明显错误，但 R2 阻值难以辨认，可能标错。",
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
