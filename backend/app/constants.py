"""Domain constants, taxonomy, and state definitions."""
from __future__ import annotations

APP_VERSION = "0.2.0"
MIB = 1024 * 1024
MAX_ARCHIVE_BYTES = 100 * MIB
DEFAULT_IMAGE_DOWNLOAD_MIB = 20
MAX_IMAGE_DOWNLOAD_MIB = 100
MAX_RESOLUTION_EDGE = 16384
RESOLUTION_PRESETS = {"720p": (1280, 720), "1080p": (1920, 1080)}
CSV_FIELDS = ["id", "file", "discipline", "subfield", "image_type", "knowledge_point", "description"]
ALLOWED_IMAGES = {".jpg", ".jpeg", ".png"}
VISION_STANDARD = 1

VISION_SUBJECTS = {
    "艺术与设计": ("艺术", "艺术理论", "设计", "音乐"),
    "商业": ("会计学", "经济学", "金融学", "管理学", "市场营销"),
    "科学": ("生物学", "化学", "地理学", "数学", "物理学"),
    "健康与医学": ("基础医学", "临床医学", "诊断与检验医学", "药学", "公共卫生"),
    "人文与社会科学": ("历史学", "文学", "社会学", "心理学"),
    "技术与工程": ("农学", "建筑与工程", "计算机科学", "电子学", "能源与动力", "材料学", "机械工程"),
}
VISION_CATEGORIES = {subject: category for category, subjects in VISION_SUBJECTS.items() for subject in subjects}
PRIORITY_SUBJECTS = (
    "农学",
    "建筑与工程",
    "基础医学",
    "生物学",
    "化学",
    "临床医学",
    "计算机科学",
    "诊断与检验医学",
    "能源与动力",
    "地理学",
    "数学",
    "机械工程",
    "音乐",
    "社会学",
    "心理学",
)

DATASET_CRITERIA = (
    "面向大学阶段，优先使用教材、专业图谱、科研和学科技术资料中的清晰专业图像。"
    "包括示意图、表格、统计图、地图、几何图、乐谱、化学结构式、医学影像、病理与显微图、工程图纸和可辨文档截图。"
    "每张图应支撑一个具体知识点，能用可辨的结构、符号、数值、单位或关系解释该知识点。"
    "排除不清晰、严重模糊、低分辨率像素化、过暗/过曝、压缩失真或关键文字结构无法有效识别的图片；"
    "同时排除宣传口号、活动横幅、标志、装饰图，以及普通风景照、建筑外观照、街景打卡照、日常人物/静物照等只有宽泛学科关联、无法支撑具体专业解析的普通照片。"
)

SITE_COLLECTION_STATUSES = (
    "discovered",
    "mapped",
    "script_ready",
    "collecting",
    "partial",
    "suspect_incomplete",
    "exhausted",
    "blocked",
)

SCOPE_STATUSES = ("pending", "collecting", "partial", "exhausted", "failed", "skipped")

RUN_STATUSES = ("queued", "running", "succeeded", "partial", "suspect_incomplete", "failed", "cancelled")

AI_STAGE_STATES = (
    "raw_collected",
    "recognition_pending",
    "recognition_running",
    "recognition_failed",
    "unrelated",
    "uncertain",
    "generation_pending",
    "generation_running",
    "generation_failed",
    "generated",
    "audit_running",
    "audit_passed",
    "audit_blocked",
    "audit_failed",
    "not_applicable",
)

AUDIT_STATUSES = ("pending", "running", "passed", "blocked", "failed")
REVIEW_STATUSES = ("pending", "approved", "rejected")
QUALITY_STATUSES = ("pass", "review", "reject")
