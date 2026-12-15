"""Normalize model errata without discarding concrete or mixed issue reports."""
from __future__ import annotations

import re
from typing import Any


_QUALIFIER = r"(?:(?:明显|可确认|可辨认|可辨识|可辨|明确|局部)(?:的)?)*"
_ISSUE_SUBJECT = r"(?:图片|图示|图像|绘图|绘制|标注|连线|公式|数值|拼写|标签|科学性|科学|结构性|结构|清晰度)"
_ISSUE_NOUN = rf"(?:(?:{_ISSUE_SUBJECT}(?:(?:或|和|与|及){_ISSUE_SUBJECT})*)?(?:错误|问题|矛盾)|笔误)"
_QUALIFIED_ISSUE = rf"{_QUALIFIER}{_ISSUE_NOUN}"
_NO_ISSUE = re.compile(
    r"(?:无|没有|正常|none|n/?a|null|nil|no\s+(?:obvious\s+)?(?:errors?|issues?)(?:\s+(?:found|detected))?"
    r"|(?:原图|图片|图中|该图|本图)?(?:中)?(?:未见|未发现|未发现有|没有发现|没有|不存在|无)"
    r"(?:影响(?:该|本|核心|电路|结构|图像|图中内容|知识点|辨认|识别|理解|判读|读图|解读|推导|正确性|准确性|成立|判断|结论|或|和|与)+的)?"
    rf"{_QUALIFIED_ISSUE}(?:(?:、|或|和|与|及){_QUALIFIED_ISSUE})*)",
    re.IGNORECASE,
)

# These clauses describe limits on what can be inferred, rather than errata.
# They are only ignored when the same report explicitly says no error was found.
_READING_NOTE = re.compile(
    r"(?:(?:图中|原图|[A-Z]+\d+)(?:未标注|未标出).+"
    r"|(?:因此|所以|故)?(?:不|不能)(?:据此|据图).+"
    r"|(?:也)?不(?:将.+作为.+依据|作为推导依据)"
    r"|(?:但)?不影响.+(?:识别|辨认|判读|读图|结论|理解)"
    r"|(?:左侧|右侧|图中|原图).+(?:难以清晰辨认|难以辨认|不够清晰|较小)"
    r"|(?:但)?.+(?:关系|结构|方向).*(?:可辨|可辨认)"
    r"|.+被红色叉线标出)"
)
_CONCRETE_ISSUE = re.compile(
    r"错误|错标|标错|标反|矛盾|不一致|不符|冲突|应为|应该|缺失|缺少|重叠|遮挡|损坏|无法|不能确认|未见确定|关键|必要"
)


def normalize_image_issue(raw_issue: Any) -> str:
    if not isinstance(raw_issue, str):
        return ""
    issue = raw_issue.strip()
    # Match every complete clause; a prefix such as “未见明显错误，但……”
    # must not conceal a specific error later in the report.
    statements = [part.strip() for part in re.split(r"[，,。.!！?？;；\n]+", issue) if part.strip()]
    negative_statements = [bool(_NO_ISSUE.fullmatch(part)) for part in statements]
    if not statements or (any(negative_statements) and all(
        negative or (_READING_NOTE.fullmatch(part) and not _CONCRETE_ISSUE.search(part))
        for part, negative in zip(statements, negative_statements)
    )):
        return ""
    return issue[:1000]
