"""Normalize model errata without discarding concrete or mixed issue reports."""
from __future__ import annotations

import re
from typing import Any


_NO_ISSUE = re.compile(
    r"(?:无|没有|正常|none|n/?a|null|nil|no\s+(?:obvious\s+)?(?:errors?|issues?)(?:\s+(?:found|detected))?"
    r"|(?:原图|图片|图中|该图|本图)?(?:中)?(?:未见|未发现|未发现有|没有发现|没有|不存在|无)"
    r"(?:影响(?:核心)?(?:电路|结构|图像|图中内容|知识点)?"
    r"(?:辨认|识别|理解|判读|解读|推导|正确性|准确性|成立)的)?"
    r"(?:明显的?|可辨的?|明确的?)?(?:错误|问题|笔误|标注错误|科学性错误|科学错误))",
    re.IGNORECASE,
)


def normalize_image_issue(raw_issue: Any) -> str:
    if not isinstance(raw_issue, str):
        return ""
    issue = raw_issue.strip()
    # Match every complete statement; a prefix such as “未见明显错误，但……”
    # must not conceal a specific error later in the report.
    statements = [part.strip() for part in re.split(r"[。.!！?？;；\n]+", issue) if part.strip()]
    if not statements or all(_NO_ISSUE.fullmatch(part) for part in statements):
        return ""
    return issue[:1000]
