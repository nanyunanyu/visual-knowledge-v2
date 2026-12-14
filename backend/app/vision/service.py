"""Vision screening, deep knowledge generation, expansion retry, and model audit."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import time
from typing import Any, Literal
from uuid import uuid4

from PIL import Image
from pydantic import BaseModel, Field
from sqlalchemy import case, select, update

from .. import config, constants, jobs, prompts
from ..db import advisory_lock, db_session, utcnow
from ..db.models import AiBatchJob, Asset, AssetAnnotation, AssetEvent, AssetSourceContext, Site
from ..errors import BusinessError
from ..usage import usage_context
from ..llm import client as llm_client
from ..storage import get_storage
from ..source_context import build_asset_context, model_evaluation, prompt_context, save_context_evaluation


class _DraftProblem(Exception):
    def __init__(self, reason: str, han: int, draft: dict[str, Any] | None):
        super().__init__(reason)
        self.reason = reason
        self.han = han
        self.draft = draft


class _UnsupportedImage(Exception):
    def __init__(self, reason: str, image_issue: str = ""):
        super().__init__(reason)
        self.reason = reason
        self.image_issue = image_issue


def _han_count(value: str) -> int:
    return len(re.findall(r"[\u4e00-\u9fff]", value))


def annotation_hash(discipline: str, subfield: str, image_type: str, knowledge_point: str, description: str) -> str:
    payload = json.dumps([discipline.strip(), subfield.strip(), image_type.strip(), knowledge_point.strip(), description.strip()], ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _encode_image_bytes(raw: bytes, *, edge: int, quality: int) -> str:
    try:
        with Image.open(io.BytesIO(raw)) as img:
            img.thumbnail((edge, edge))
            out = io.BytesIO()
            img.convert("RGB").save(out, format="JPEG", quality=quality)
            return base64.b64encode(out.getvalue()).decode("ascii")
    except Exception as exc:
        raise BusinessError(409, f"图片文件读取或缩放失败：{exc}") from exc


def _encode_asset_image(storage_key: str, *, edge: int, quality: int) -> str:
    return _encode_image_bytes(get_storage().read_bytes(storage_key), edge=edge, quality=quality)


def _vision_model_settings() -> tuple[str, str, str]:
    prof = config.profile("vision")
    if not prof["api_key"] or not prof["model"]:
        raise BusinessError(503, "请先在设置页配置视觉模型")
    return config.provider_base_url(prof["base_url"]), prof["api_key"], prof["model"]


def _audit_model_settings() -> tuple[str, str, str, str]:
    eff = config.effective_audit_profile()
    if not eff["_api_key"] or not eff["effective_model"]:
        raise BusinessError(503, "请先在设置页配置审核模型或视觉模型")
    return config.provider_base_url(eff["effective_base_url"]), eff["_api_key"], eff["effective_model"], eff["effective_reasoning_effort"]


def _call_vision_responses(
    base: str,
    api_key: str,
    model: str,
    effort: str,
    action: str,
    prompt: str,
    encoded_b64: str,
    max_output_tokens: int,
    usage: dict[str, Any],
) -> dict[str, Any]:
    body = {
        "model": model,
        "stream": True,
        "store": False,
        "max_output_tokens": max_output_tokens,
        "reasoning": {"effort": effort},
        "input": [
            {
                "role": "user",
                "content": [
                    {"type": "input_text", "text": prompt},
                    {"type": "input_image", "image_url": f"data:image/jpeg;base64,{encoded_b64}"},
                ],
            }
        ],
    }
    usage["requested"] = True
    res = None
    for attempt in range(2):
        try:
            res = llm_client.responses_request_with_fallback(base, api_key, action, body, timeout=180)
            break
        except BusinessError as exc:
            transient = llm_client.is_transient_error(exc.__cause__ or exc)
            if attempt or not (transient or "事件流没有可用内容" in str(exc.detail)):
                raise
            time.sleep(1)
    if res is None:
        raise BusinessError(502, f"{action}失败：无有效响应")
    rep = llm_client.normalized_usage(res.get("usage"))
    usage["prompt_tokens"] = usage.get("prompt_tokens", 0) + rep["prompt_tokens"]
    usage["completion_tokens"] = usage.get("completion_tokens", 0) + rep["completion_tokens"]
    return res


def _parse_json_dict(res: dict[str, Any]) -> dict[str, Any]:
    text = llm_client.response_answer(res)
    if not text:
        raise ValueError("empty")
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.I)
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise ValueError("not dict")
    return parsed


def _normalize_image_issue(raw_issue: Any) -> str:
    if not isinstance(raw_issue, str):
        return ""
    cl = raw_issue.strip()
    if not cl or cl.lower() in {"无", "没有", "无明显错误", "未发现错误", "正常", "none", "n/a", "null"}:
        return ""
    return cl[:1000]


def _accept_generation(parsed: dict[str, Any], subject: str, image_type: str) -> dict[str, str]:
    supported_val = parsed.get("supported")
    if isinstance(supported_val, str):
        low = supported_val.strip().lower()
        if low == "false":
            supported_val = False
        elif low == "true":
            supported_val = True
    if supported_val is False:
        image_issue = _normalize_image_issue(parsed.get("image_issue"))
        reason = str(parsed.get("reason") or image_issue or "").strip()[:500]
        raise _UnsupportedImage(reason or "图片内容不足以生成合适的知识点", image_issue=image_issue)
    if supported_val is not True:
        raise _DraftProblem("模型未返回有效的 supported=true|false 结构", 0, None)

    def req_text(k: str, lo: int, hi: int) -> str:
        val = parsed.get(k)
        if not isinstance(val, str) or not lo <= len(val.strip()) <= hi:
            raise ValueError(k)
        return val.strip()

    try:
        kp = req_text("knowledge_point", 4, 300)
        evidence = req_text("image_evidence", 45, 4000)
        explanation = req_text("explanation", 1, 5000)
    except ValueError as exc:
        raise _DraftProblem("模型输出字段不完整或长度不符合要求", 0, parsed) from exc

    image_issue = _normalize_image_issue(parsed.get("image_issue"))

    han = _han_count(explanation)
    draft = {"supported": True, "image_issue": image_issue, "knowledge_point": kp, "image_evidence": evidence, "explanation": explanation}
    if han < 150:
        raise _DraftProblem("解析正文不足 150 个汉字", han, draft)

    def alnum(v: str) -> str:
        return re.sub(r"[\s\W_]", "", v)

    ev_norm, ex_norm = alnum(evidence), alnum(explanation)
    sentences = [alnum(p) for p in re.split(r"[。！？；;\n]", evidence + "\n" + explanation)]
    repeated = [p for p in sentences if len(p) >= 8]
    if len(ev_norm) < 40:
        raise _DraftProblem("图像依据有效字符不足", han, draft)
    if len(ex_norm) < 90 or len(set(repeated)) < 3 or len(set(repeated)) < len(repeated) * 0.75:
        raise _DraftProblem("解析正文存在重复句子或过短", han, draft)
    if ev_norm in ex_norm or ex_norm in ev_norm:
        raise _DraftProblem("图像依据与解析正文互相整段包含", han, draft)
    if kp in {*constants.VISION_CATEGORIES, *constants.VISION_SUBJECTS, image_type, "待生成", "知识点", "图片描述", "不足以生成知识点", "无法生成知识点"}:
        raise _DraftProblem("主知识点表述过宽或未给出有效知识点", han, draft)

    return {
        "discipline": constants.VISION_CATEGORIES.get(subject, "待分类"),
        "subfield": subject or "待分类",
        "image_type": image_type,
        "knowledge_point": kp,
        "description": f"图像依据：{evidence}\n知识解析：{explanation}",
        "image_issue": image_issue,
    }


def _accept_audit(parsed: dict[str, Any]) -> dict[str, Any]:
    passed = parsed.get("passed")
    if type(passed) is not bool:
        raise ValueError("passed")
    summary = str(parsed.get("summary") or "").strip()[:1000]
    fix_instruction = str(parsed.get("fix_instruction") or "").strip()[:2000]
    raw_issues = parsed.get("blocking_issues") or []
    if not isinstance(raw_issues, list):
        raise ValueError("blocking_issues")
    trivial = {"无", "没有", "无阻断项", "未发现阻断项", "无错误", "none", "n/a", "null"}
    issues: list[dict[str, str]] = []
    for entry in raw_issues:
        if isinstance(entry, str) and entry.strip().lower() not in trivial:
            issues.append({"category": "阻断项", "detail": entry.strip()[:500]})
        elif isinstance(entry, dict):
            cat = str(entry.get("category") or "阻断项").strip()[:60] or "阻断项"
            det = str(entry.get("detail") or entry.get("reason") or "").strip()
            if det and det.lower() not in trivial:
                issues.append({"category": cat, "detail": det[:500]})
    if passed and issues:
        passed = False
    if not passed and not issues:
        issues = [{"category": "阻断项", "detail": summary[:500] or "模型审核未通过"}]
    if passed and not summary:
        summary = "模型审核通过，未发现阻断项。"
    elif not passed and not summary:
        summary = issues[0]["detail"]
    if not passed and not fix_instruction:
        fix_instruction = "；".join(i["detail"] for i in issues[:3])
    return {"passed": passed, "blocking_issues": issues, "summary": summary, "fix_instruction": fix_instruction}


_FILTERED_STAGE_STATES = frozenset({"unrelated", "uncertain"})
_NON_ACADEMIC_EXCLUSION_RE = re.compile(
    r"(?:"
    r"模糊|不清晰|清晰度不足|低分辨率|像素化|马赛克|过暗|过曝|黑块遮挡|渲染损坏|严重失真|"
    r"纯?装饰|抽象(?:装饰|图形|色块|曲线|形状)?|卡通|"
    r"风景照|建筑外观|旅游打卡|日常(?:人物|合影|生活)|生活照|人物肖像|宣传(?:海报|拼图|横幅)|徽标|Logo|会议(?:会场|现场)|"
    r"(?:没有|缺少|未呈现|缺乏|不含)[^，。；]*?可辨[^，。；]*?(?:专业结构|内部结构|解剖结构|专业细节|学科内容|专业内容)|"
    r"无足以支撑具体知识点的学科内容"
    r")"
)
_TARGET_MISMATCH_RE = re.compile(
    r"(?:(?:目标|指定|预设|当前|原)(?:学科|主题)|(?:不符合|不满足)(?:目标|指定|预设|当前|[^，。；]*?学科))"
)
_CONTRAST_EXPLAIN_RE = re.compile(r"(?:说明|讲解|解释|展示|体现|属于|适合).*?(?:但|却|而|未|没有|不能)")


def _strip_subject_context(context: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in context.items() if k not in {"subject", "topic"}}


def _effective_subject_context(context: dict[str, Any], *, detected_subject: str) -> dict[str, Any]:
    clean_detected = detected_subject.strip()
    original_subject = str(context.get("subject") or "").strip()
    updated = dict(context)
    if clean_detected and original_subject and clean_detected != original_subject:
        updated["subject"] = clean_detected
        updated.pop("topic", None)
    return updated


def _should_retry_cross_subject(scr: dict[str, Any], context: dict[str, Any]) -> bool:
    if scr.get("relevance") != "unrelated":
        return False
    preset_subject = str(context.get("subject") or "").strip()
    preset_topic = str(context.get("topic") or "").strip()
    if not (preset_subject or preset_topic):
        return False
    if scr.get("off_target_subject") is True:
        return True
    reason = str(scr.get("reason") or "")
    has_target_mismatch = bool(_TARGET_MISMATCH_RE.search(reason))
    if _NON_ACADEMIC_EXCLUSION_RE.search(reason) and not has_target_mismatch:
        return False
    if has_target_mismatch:
        return True
    if preset_subject and any(sub != preset_subject and sub in reason for sub in constants.VISION_CATEGORIES):
        return True
    if preset_subject and preset_subject in reason and _CONTRAST_EXPLAIN_RE.search(reason):
        return True
    return False


def _transition_ai_stage(db, ann: AssetAnnotation, site_id: str | None, next_state: str) -> None:
    prev_state = ann.ai_stage_state
    ann.ai_stage_state = next_state
    if not site_id:
        return
    was_filtered = prev_state in _FILTERED_STAGE_STATES
    now_filtered = next_state in _FILTERED_STAGE_STATES
    if was_filtered == now_filtered:
        return
    delta = 1 if now_filtered else -1
    db.execute(
        update(Site)
        .where(Site.id == site_id)
        .values(
            filtered_vision_count=case(
                (Site.filtered_vision_count + delta < 0, 0),
                else_=Site.filtered_vision_count + delta,
            )
        )
    )


def _asset_context(asset: Asset, ann: AssetAnnotation) -> dict[str, Any]:
    context = {k: v for k, v in (ann.target_context_json or {}).items() if not k.startswith("source_description")}
    if asset.raw_title:
        context.setdefault("raw_title", asset.raw_title[:200])
    with db_session() as db:
        source_context = db.get(AssetSourceContext, asset.id)
        source_data = build_asset_context(asset, source_context)
    context.update(source_data)
    return context


def _run_screening_encoded(
    encoded: str,
    context: dict[str, Any],
    settings: tuple[str, str, str],
    *,
    usage_asset_id: str = "",
    usage_site_id: str = "",
    unbiased_retry: bool = False,
) -> dict[str, Any]:
    base, api_key, model = settings
    retry_note = f"\n{prompts.VISION_RECOGNITION_UNBIASED_RETRY_NOTE}" if unbiased_retry else ""
    prompt = prompts.render_prompt(
        "vision_recognition",
        {"subjects": "、".join(constants.VISION_CATEGORIES), "context_label": json.dumps({k: v for k, v in context.items() if not k.startswith("source_description")}, ensure_ascii=False)},
        suffix=f'{retry_note}\n只返回 JSON：{{"relevance":"related|unrelated|uncertain","reason":"...","subject":"...","image_type":"...","off_target_subject":false,"source_description_status":"missing|unassessed|helpful|limited|rejected","source_description_reason":"..."}}',
    )
    prompt += prompt_context(context)
    usage: dict[str, Any] = {}
    try:
        with usage_context(site_id=usage_site_id, asset_id=usage_asset_id, stage="recognition"):
            res = _call_vision_responses(base, api_key, model, config.vision_reasoning_effort(), "视觉初筛", prompt, encoded, 16384, usage)
        parsed = _parse_json_dict(res)
        rel = str(parsed.get("relevance") or "").strip()
        if rel not in {"related", "unrelated", "uncertain"}:
            raise ValueError("invalid relevance")
        reason = str(parsed.get("reason") or "").strip()[:500]
        subject = str(parsed.get("subject") or "").strip()[:100] if rel == "related" else ""
        image_type = str(parsed.get("image_type") or "").strip()[:100] if rel == "related" else ""
        raw_off = parsed.get("off_target_subject")
        off_target_subject = (raw_off is True or (isinstance(raw_off, str) and raw_off.strip().lower() == "true")) if rel == "unrelated" else False
        if rel == "related":
            if subject not in constants.VISION_CATEGORIES or len(reason) < 8:
                raise ValueError("invalid subject/reason")
        evaluation = model_evaluation(parsed, context)
        return {
            "relevance": rel,
            "reason": reason,
            "subject": subject,
            "image_type": image_type,
            "off_target_subject": off_target_subject,
            **evaluation,
        }
    except BusinessError:
        raise
    except Exception as exc:
        raise BusinessError(502, f"视觉初筛返回异常：{exc}") from exc


def _run_screening_with_fallback(
    encoded: str,
    context: dict[str, Any],
    settings: tuple[str, str, str],
    *,
    usage_asset_id: str = "",
    usage_site_id: str = "",
) -> dict[str, Any]:
    scr = _run_screening_encoded(
        encoded,
        context,
        settings,
        usage_asset_id=usage_asset_id,
        usage_site_id=usage_site_id,
    )
    if not _should_retry_cross_subject(scr, context):
        return {**scr, "fallback_reclassified": False}

    retry_context = _strip_subject_context(context)
    if scr.get("source_description_status") == "rejected":
        retry_context = {k: v for k, v in retry_context.items() if k != "source_description"}
        retry_context["source_description_status"] = "rejected"
        if scr.get("source_description_reason"):
            retry_context["source_description_reason"] = scr["source_description_reason"]

    retry = _run_screening_encoded(
        encoded,
        retry_context,
        settings,
        usage_asset_id=usage_asset_id,
        usage_site_id=usage_site_id,
        unbiased_retry=True,
    )
    if scr.get("source_description_status") == "rejected" and retry.get("source_description_status") != "rejected":
        retry["source_description_status"] = "rejected"
        retry["source_description_reason"] = scr.get("source_description_reason") or retry.get("source_description_reason", "")
    return {**retry, "fallback_reclassified": retry.get("relevance") == "related"}


def _run_screening(asset: Asset, ann: AssetAnnotation, settings: tuple[str, str, str]) -> dict[str, Any]:
    encoded = _encode_asset_image(asset.storage_key, edge=1024, quality=78)
    return _run_screening_with_fallback(
        encoded,
        _asset_context(asset, ann),
        settings,
        usage_asset_id=asset.id,
        usage_site_id=asset.source_site_id or "",
    )


def _run_generation_encoded(
    encoded: str,
    context: dict[str, Any],
    settings: tuple[str, str, str],
    *,
    subject: str,
    image_type: str,
    fix_context: dict[str, Any] | None = None,
    usage_asset_id: str = "",
    usage_site_id: str = "",
) -> dict[str, Any]:
    base, api_key, model = settings
    classification = json.dumps({"学科": subject, "图像类型": image_type or "专业图像"}, ensure_ascii=False)
    gen_suffix = '\n只返回 JSON：{"supported":true|false,"image_issue":"无或具体图片错误说明","knowledge_point":"...","image_evidence":"...","explanation":"...","reason":"supported为false时必填不足以生成知识点的原因","source_description_status":"missing|unassessed|helpful|limited|rejected","source_description_reason":"..."}'
    base_prompt = prompts.render_prompt(
        "vision_generation",
        {"classification": classification, "context_label": json.dumps({k: v for k, v in context.items() if not k.startswith("source_description")}, ensure_ascii=False)},
        suffix=gen_suffix,
    )
    base_prompt += prompt_context(context)
    if fix_context:
        issues_txt = "\n".join(f"- [{i.get('category')}] {i.get('detail')}" for i in fix_context.get("blocking_issues") or [])
        draft_json = json.dumps(fix_context.get("draft") or {}, ensure_ascii=False)
        fix_body = prompts.render_prompt(
            "vision_audit_fix",
            {"blocking_issues": issues_txt, "fix_instruction": str(fix_context.get("fix_instruction") or ""), "draft": draft_json},
            suffix=f"\n上一稿：{draft_json}" if "{{draft}}" not in prompts.raw_template("vision_audit_fix") else "",
        )
        active_prompt = f"{base_prompt}\n\n{fix_body}"
    else:
        active_prompt = base_prompt

    usage: dict[str, Any] = {}
    problem: _DraftProblem | None = None
    for attempt in range(2):
        with usage_context(site_id=usage_site_id, asset_id=usage_asset_id, stage="audit_fix" if fix_context else "generation"):
            res = _call_vision_responses(
                base,
                api_key,
                model,
                config.vision_reasoning_effort(),
                "知识点修正" if fix_context else "知识点生成",
                active_prompt,
                encoded,
                32768,
                usage,
            )
        try:
            parsed = _parse_json_dict(res)
            evaluation = model_evaluation(parsed, context)
            if usage_asset_id:
                save_context_evaluation(
                    usage_asset_id,
                    status=evaluation["source_description_status"],
                    reason=evaluation["source_description_reason"],
                    prompt_injected=evaluation["source_description_prompt_injected"],
                )
            if evaluation["source_description_status"] == "rejected":
                old_source_prompt = prompt_context(context)
                context = {k: v for k, v in context.items() if k != "source_description"}
                context.update({k: v for k, v in evaluation.items() if k != "source_description_prompt_injected"})
                base_prompt = base_prompt.replace(old_source_prompt, prompt_context(context))
            accepted = _accept_generation(parsed, subject, image_type or "专业图像")
            return {**accepted, **evaluation}
        except _UnsupportedImage:
            raise
        except BusinessError:
            raise
        except _DraftProblem as exc:
            problem = exc
        except Exception:
            problem = _DraftProblem("模型未返回可解析的知识点 JSON", 0, None)
        if attempt == 1:
            break
        draft_str = json.dumps(problem.draft, ensure_ascii=False) if problem.draft else ""
        exp_body = prompts.render_prompt(
            "vision_expansion",
            {"reason": problem.reason, "han_count": str(problem.han), "draft": draft_str},
            suffix=f"\n上一稿：{draft_str}" if "{{draft}}" not in prompts.raw_template("vision_expansion") else "",
        )
        active_prompt = f"{base_prompt}\n\n{exp_body}"
    assert problem is not None
    raise BusinessError(502, f"{problem.reason}（实测 {problem.han} 个汉字）")


def _run_generation(
    asset: Asset,
    ann: AssetAnnotation,
    settings: tuple[str, str, str],
    *,
    subject: str,
    image_type: str,
    fix_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    encoded = _encode_asset_image(asset.storage_key, edge=1600, quality=88)
    context = _effective_subject_context(_asset_context(asset, ann), detected_subject=subject)
    return _run_generation_encoded(
        encoded,
        context,
        settings,
        subject=subject,
        image_type=image_type,
        fix_context=fix_context,
        usage_asset_id=asset.id,
        usage_site_id=asset.source_site_id or "",
    )


def _run_audit_encoded(
    encoded: str,
    context: dict[str, Any],
    annotation: dict[str, Any],
    settings: tuple[str, str, str, str],
    *,
    usage_asset_id: str = "",
    usage_site_id: str = "",
) -> dict[str, Any]:
    base, api_key, model, effort = settings
    classification = json.dumps({"大类": annotation["discipline"], "学科": annotation["subfield"], "图像类型": annotation["image_type"]}, ensure_ascii=False)
    ann_payload: dict[str, Any] = {"knowledge_point": annotation["knowledge_point"], "description": annotation["description"]}
    if annotation.get("image_issue"):
        ann_payload["image_issue"] = annotation["image_issue"]
    prompt = prompts.render_prompt(
        "vision_audit",
        {
            "classification": classification,
            "annotation": json.dumps(ann_payload, ensure_ascii=False),
            "context_label": json.dumps({k: v for k, v in context.items() if not k.startswith("source_description")}, ensure_ascii=False),
        },
        suffix='\n只返回 JSON：{"passed":true,"blocking_issues":[{"category":"图片有误未指出|知识点错误|过度推理|图文不符|图像不可用","detail":"..."}],"summary":"...","fix_instruction":"..."}',
    )
    prompt += prompt_context(context)
    usage: dict[str, Any] = {}
    try:
        with usage_context(site_id=usage_site_id, asset_id=usage_asset_id, stage="audit"):
            res = _call_vision_responses(base, api_key, model, effort, "模型审核", prompt, encoded, 16384, usage)
        parsed = _parse_json_dict(res)
        out = _accept_audit(parsed)
        return out
    except BusinessError:
        raise
    except Exception as exc:
        raise BusinessError(502, f"模型审核结果解析失败：{exc}") from exc


def _run_audit(asset: Asset, ann: AssetAnnotation, annotation: dict[str, str], settings: tuple[str, str, str, str]) -> dict[str, Any]:
    encoded = _encode_asset_image(asset.storage_key, edge=1600, quality=88)
    context = _effective_subject_context(_asset_context(asset, ann), detected_subject=str(annotation.get("subfield") or ""))
    return _run_audit_encoded(
        encoded,
        context,
        annotation,
        settings,
        usage_asset_id=asset.id,
        usage_site_id=asset.source_site_id or "",
    )


def _mark_asset_insufficient(
    asset_id: str,
    site_id: str,
    reason: str,
    image_issue: str = "",
    *,
    source: str = "生成阶段",
) -> dict[str, Any]:
    with db_session() as db:
        advisory_lock(db, f"asset:{asset_id}")
        ann = db.get(AssetAnnotation, asset_id)
        if ann:
            _transition_ai_stage(db, ann, site_id, "uncertain")
            ann.ai_reason = reason[:500]
            ann.ai_error = ""
            if not ann.edited_by_human and not ann.reviewed_by_human:
                ann.discipline = "待分类"
                ann.subfield = "待分类"
                ann.image_type = ""
                ann.knowledge_point = "待生成"
                ann.description = ""
                ann.image_issue = image_issue
                ann.suggestion_json = None
                ann.audit_status = "pending"
                ann.audit_summary = ""
                ann.audit_issues_json = []
                ann.audit_fix_instruction = ""
            ann.active_job_id = None
            ann.updated_at = utcnow()
        db.add(AssetEvent(asset_id=asset_id, action="ai_screened", detail=f"{source}判定不足以生成知识点：{reason}"))
    return {"asset_id": asset_id, "ai_stage_state": "uncertain", "reason": reason}


def process_asset_pipeline(asset_id: str, *, mode: Literal["pipeline", "generate", "audit"] = "pipeline", job_id: str | None = None) -> dict[str, Any]:
    vis_settings = None if mode == "audit" else _vision_model_settings()
    aud_settings = _audit_model_settings()

    with db_session() as db:
        asset = db.get(Asset, asset_id)
        ann = db.get(AssetAnnotation, asset_id)
        if not asset or not ann:
            raise BusinessError(404, "资产不存在")
        if asset.quality == "reject":
            raise BusinessError(409, "图片损坏，无法提交 AI 处理")
        asset_snap = asset
        ann_snap = ann
        db.expunge(asset_snap)
        db.expunge(ann_snap)

    if mode == "audit":
        if not ann_snap.knowledge_point.strip() or ann_snap.knowledge_point.strip() == "待生成" or not ann_snap.description.strip():
            raise BusinessError(409, "请先生成或填写知识点再审核")
        annotation = {
            "discipline": ann_snap.discipline,
            "subfield": ann_snap.subfield,
            "image_type": ann_snap.image_type or "专业图像",
            "knowledge_point": ann_snap.knowledge_point,
            "description": ann_snap.description,
            "image_issue": ann_snap.image_issue,
        }
        try:
            audit_res = _run_audit(asset_snap, ann_snap, annotation, aud_settings)
            c_hash = annotation_hash(annotation["discipline"], annotation["subfield"], annotation["image_type"], annotation["knowledge_point"], annotation["description"])
            with db_session() as db:
                advisory_lock(db, f"asset:{asset_id}")
                ann = db.get(AssetAnnotation, asset_id)
                if ann:
                    ann.audit_target = "record"
                    ann.audit_status = "passed" if audit_res["passed"] else "blocked"
                    ann.audit_summary = audit_res["summary"]
                    ann.audit_issues_json = audit_res["blocking_issues"]
                    ann.audit_fix_instruction = audit_res["fix_instruction"]
                    ann.audit_model = aud_settings[2]
                    ann.audit_attempts += 1
                    ann.audited_at = utcnow()
                    ann.audited_content_hash = c_hash
                    _transition_ai_stage(db, ann, asset_snap.source_site_id, "audit_passed" if audit_res["passed"] else "audit_blocked")
                    ann.ai_error = ""
                    ann.active_job_id = None
                    ann.updated_at = utcnow()
                    db.add(AssetEvent(asset_id=asset_id, action="ai_audited", detail=f"模型审核：{'通过' if audit_res['passed'] else '发现阻断项'}"))
            return {"asset_id": asset_id, "audit_status": "passed" if audit_res["passed"] else "blocked", "summary": audit_res["summary"]}
        except Exception as exc:
            msg = config.redact_secrets(str(exc.detail) if isinstance(exc, BusinessError) else str(exc))[:1000]
            with db_session() as db:
                ann = db.get(AssetAnnotation, asset_id)
                if ann:
                    ann.audit_status = "failed"
                    _transition_ai_stage(db, ann, asset_snap.source_site_id, "audit_failed")
                    ann.ai_error = msg
                    ann.active_job_id = None
                    ann.updated_at = utcnow()
            raise

    # Step 1: Screening (skip if already screened_related and mode == generate)
    assert vis_settings is not None
    subject = ann_snap.subfield if ann_snap.subfield in constants.VISION_CATEGORIES else ""
    image_type = ann_snap.image_type

    if mode == "pipeline" or not subject:
        prev_subject = subject or str((ann_snap.target_context_json or {}).get("subject") or "").strip()
        try:
            with db_session() as db:
                advisory_lock(db, f"asset:{asset_id}")
                ann = db.get(AssetAnnotation, asset_id)
                if ann:
                    _transition_ai_stage(db, ann, asset_snap.source_site_id, "recognition_running")
            scr = _run_screening(asset_snap, ann_snap, vis_settings)
            save_context_evaluation(
                asset_id,
                status=scr.get("source_description_status", "unassessed"),
                reason=scr.get("source_description_reason", ""),
                prompt_injected=bool(scr.get("source_description_prompt_injected")),
            )
            if scr["relevance"] != "related":
                with db_session() as db:
                    advisory_lock(db, f"asset:{asset_id}")
                    ann = db.get(AssetAnnotation, asset_id)
                    if ann:
                        _transition_ai_stage(db, ann, asset_snap.source_site_id, scr["relevance"])
                        ann.ai_reason = scr["reason"]
                        ann.ai_error = ""
                        ann.active_job_id = None
                        ann.updated_at = utcnow()
                    db.add(AssetEvent(asset_id=asset_id, action="ai_screened", detail=f"初筛 {scr['relevance']}：{scr['reason']}"))
                return {"asset_id": asset_id, "ai_stage_state": scr["relevance"], "reason": scr["reason"]}
            subject = scr["subject"]
            image_type = scr["image_type"]
            with db_session() as db:
                advisory_lock(db, f"asset:{asset_id}")
                ann = db.get(AssetAnnotation, asset_id)
                if ann:
                    allow_direct = not ann.edited_by_human and not ann.reviewed_by_human
                    if allow_direct:
                        ann.discipline = constants.VISION_CATEGORIES.get(subject, "待分类")
                        ann.subfield = subject
                        ann.image_type = image_type
                    ann.ai_reason = scr["reason"]
                    _transition_ai_stage(db, ann, asset_snap.source_site_id, "generation_running")
                    ann.updated_at = utcnow()
                    if prev_subject and subject != prev_subject:
                        mode_tag = "无偏置复筛确认" if scr.get("fallback_reclassified") else "跨学科重分类"
                        prefix = "初筛纠正学科" if allow_direct else "初筛建议纠正学科"
                        db.add(AssetEvent(asset_id=asset_id, action="ai_subject_corrected", detail=f"{prefix}：{prev_subject} → {subject}（{mode_tag}）"))
        except Exception as exc:
            msg = config.redact_secrets(str(exc.detail) if isinstance(exc, BusinessError) else str(exc))[:1000]
            with db_session() as db:
                advisory_lock(db, f"asset:{asset_id}")
                ann = db.get(AssetAnnotation, asset_id)
                if ann:
                    _transition_ai_stage(db, ann, asset_snap.source_site_id, "recognition_failed")
                    ann.ai_error = msg
                    ann.active_job_id = None
                    ann.updated_at = utcnow()
            raise

    # Step 2: Generation
    try:
        with db_session() as db:
            advisory_lock(db, f"asset:{asset_id}")
            ann = db.get(AssetAnnotation, asset_id)
            if ann:
                _transition_ai_stage(db, ann, asset_snap.source_site_id, "generation_running")
        gen = _run_generation(asset_snap, ann_snap, vis_settings, subject=subject, image_type=image_type)
    except _UnsupportedImage as exc:
        return _mark_asset_insufficient(
            asset_id,
            asset_snap.source_site_id or "",
            exc.reason,
            exc.image_issue,
            source="生成阶段",
        )
    except Exception as exc:
        msg = config.redact_secrets(str(exc.detail) if isinstance(exc, BusinessError) else str(exc))[:1000]
        with db_session() as db:
            advisory_lock(db, f"asset:{asset_id}")
            ann = db.get(AssetAnnotation, asset_id)
            if ann:
                _transition_ai_stage(db, ann, asset_snap.source_site_id, "generation_failed")
                ann.ai_error = msg
                ann.active_job_id = None
                ann.updated_at = utcnow()
        raise

    # Step 3: Model Audit (+ 1 automatic fix retry if blocked)
    try:
        with db_session() as db:
            advisory_lock(db, f"asset:{asset_id}")
            ann = db.get(AssetAnnotation, asset_id)
            if ann:
                _transition_ai_stage(db, ann, asset_snap.source_site_id, "audit_running")
                ann.audit_status = "running"
                ann.updated_at = utcnow()
        audit_res = _run_audit(asset_snap, ann_snap, gen, aud_settings)
    except Exception as exc:
        msg = config.redact_secrets(str(exc.detail) if isinstance(exc, BusinessError) else str(exc))[:1000]
        with db_session() as db:
            advisory_lock(db, f"asset:{asset_id}")
            ann = db.get(AssetAnnotation, asset_id)
            if ann:
                _transition_ai_stage(db, ann, asset_snap.source_site_id, "audit_failed")
                ann.audit_status = "failed"
                ann.ai_error = msg
                ann.active_job_id = None
                ann.updated_at = utcnow()
        raise
    attempts = 1
    if not audit_res["passed"]:
        try:
            fixed = _run_generation(
                asset_snap,
                ann_snap,
                vis_settings,
                subject=subject,
                image_type=image_type,
                fix_context={
                    "blocking_issues": audit_res["blocking_issues"],
                    "fix_instruction": audit_res["fix_instruction"],
                    "draft": {
                        "knowledge_point": gen["knowledge_point"],
                        "description": gen["description"],
                        "image_issue": gen["image_issue"],
                    },
                },
            )
            gen = fixed
            audit_res = _run_audit(asset_snap, ann_snap, gen, aud_settings)
            attempts = 2
        except _UnsupportedImage as exc:
            return _mark_asset_insufficient(
                asset_id,
                asset_snap.source_site_id or "",
                exc.reason,
                exc.image_issue,
                source="审核修正阶段",
            )
        except Exception:
            pass

    c_hash = annotation_hash(gen["discipline"], gen["subfield"], gen["image_type"], gen["knowledge_point"], gen["description"])
    with db_session() as db:
        advisory_lock(db, f"asset:{asset_id}")
        ann = db.get(AssetAnnotation, asset_id)
        if not ann:
            return {"asset_id": asset_id}
        apply_direct = not ann.edited_by_human and not ann.reviewed_by_human
        if apply_direct:
            ann.discipline = gen["discipline"]
            ann.subfield = gen["subfield"]
            ann.image_type = gen["image_type"]
            ann.knowledge_point = gen["knowledge_point"]
            ann.description = gen["description"]
            ann.image_issue = gen["image_issue"]
            ann.audit_target = "record"
            ann.suggestion_json = None
        else:
            ann.audit_target = "suggestion"
            ann.suggestion_json = gen
        ann.audit_status = "passed" if audit_res["passed"] else "blocked"
        ann.audit_summary = audit_res["summary"]
        ann.audit_issues_json = audit_res["blocking_issues"]
        ann.audit_fix_instruction = audit_res["fix_instruction"]
        ann.audit_model = aud_settings[2]
        ann.audit_attempts += attempts
        ann.audited_at = utcnow()
        ann.audited_content_hash = c_hash
        final_state = "audit_passed" if audit_res["passed"] else "audit_blocked"
        _transition_ai_stage(db, ann, asset_snap.source_site_id, final_state)
        ann.ai_error = ""
        ann.active_job_id = None
        ann.updated_at = utcnow()
        db.add(AssetEvent(asset_id=asset_id, action="ai_generated", detail=f"AI 生成并审核（{'通过' if audit_res['passed'] else '发现阻断项'}）"))

    return {"asset_id": asset_id, "ai_stage_state": final_state, "applied": apply_direct, "audit_summary": audit_res["summary"]}


class AiBatchInput(BaseModel):
    mode: Literal["pipeline", "generate", "audit"] = "pipeline"
    asset_ids: list[str] | None = Field(default=None, max_length=1000)
    site_id: str = ""
    delivery_batch_id: str = ""
    discipline: str = ""
    subfield: str = ""
    ai_stage_state: str = ""
    limit: int = Field(default=500, ge=1, le=2000)


def submit_single_asset_ai(asset_id: str, mode: Literal["pipeline", "generate", "audit"] = "pipeline") -> dict[str, Any]:
    _vision_model_settings()
    _audit_model_settings()
    with db_session() as db:
        advisory_lock(db, f"asset:{asset_id}")
        asset = db.get(Asset, asset_id)
        ann = db.get(AssetAnnotation, asset_id)
        if not asset or not ann:
            raise BusinessError(404, "资产不存在")
        if asset.quality == "reject":
            raise BusinessError(409, "图片已损坏，无法提交 AI")
        kind = "vision_audit" if mode == "audit" else "vision_pipeline"
        job_id = jobs.submit(db, kind, scope=f"asset-ai:{asset_id}", asset_id=asset_id, total=1, payload={"mode": mode})
        ann.active_job_id = job_id
        return {"job_id": job_id, "status": "queued"}


def submit_bulk_ai(payload: AiBatchInput) -> dict[str, Any]:
    _vision_model_settings()
    _audit_model_settings()
    with db_session() as db:
        advisory_lock(db, "ai-batch-submit")
        stmt = select(Asset.id).join(AssetAnnotation, AssetAnnotation.asset_id == Asset.id).where(
            Asset.quality != "reject",
            AssetAnnotation.active_job_id.is_(None),
        )
        if payload.asset_ids:
            stmt = stmt.where(Asset.id.in_(payload.asset_ids))
        else:
            if payload.site_id:
                stmt = stmt.where(Asset.source_site_id == payload.site_id)
            if payload.delivery_batch_id:
                stmt = stmt.where(Asset.delivery_batch_id == payload.delivery_batch_id)
            if payload.discipline:
                stmt = stmt.where(AssetAnnotation.discipline == payload.discipline)
            if payload.subfield:
                stmt = stmt.where(AssetAnnotation.subfield == payload.subfield)
            if payload.ai_stage_state:
                if payload.ai_stage_state == "failed":
                    stmt = stmt.where(AssetAnnotation.ai_stage_state.in_(("recognition_failed", "generation_failed", "audit_failed")))
                else:
                    stmt = stmt.where(AssetAnnotation.ai_stage_state == payload.ai_stage_state)
            elif payload.mode in {"pipeline", "generate"}:
                stmt = stmt.where(
                    AssetAnnotation.ai_stage_state.in_(("raw_collected", "recognition_pending", "recognition_failed", "generation_failed", "audit_failed")),
                    AssetAnnotation.edited_by_human.is_(False),
                )
            else:
                stmt = stmt.where(AssetAnnotation.knowledge_point != "待生成")

        ids = list(db.scalars(stmt.order_by(Asset.created_at.desc()).limit(payload.limit)).all())
        if not ids:
            raise BusinessError(409, "当前筛选下没有可提交 AI 处理的资产")

        batch_job_id = str(uuid4())
        db.add(AiBatchJob(id=batch_job_id, mode=payload.mode, status="running", site_id=payload.site_id or None, total=len(ids)))
        job_id = jobs.submit(
            db,
            "vision_batch",
            scope=f"ai-batch:{batch_job_id}",
            site_id=payload.site_id or None,
            total=len(ids),
            payload={"ai_batch_id": batch_job_id, "asset_ids": ids, "mode": payload.mode},
        )
        return {"ai_batch_id": batch_job_id, "job_id": job_id, "total": len(ids), "status": "running"}


def cancel_ai_batch(ai_batch_id: str) -> dict[str, Any]:
    with db_session() as db:
        bj = db.get(AiBatchJob, ai_batch_id)
        if not bj:
            raise BusinessError(404, "批量 AI 任务不存在")
        if bj.status in {"queued", "running"}:
            bj.status = "cancelled"
            bj.updated_at = utcnow()
        return {"ok": True, "status": bj.status}


def list_ai_batches(limit: int = 20) -> list[dict[str, Any]]:
    with db_session() as db:
        rows = db.scalars(select(AiBatchJob).order_by(AiBatchJob.created_at.desc()).limit(limit)).all()
        return [
            {
                "id": r.id,
                "mode": r.mode,
                "status": r.status,
                "site_id": r.site_id,
                "total": r.total,
                "processed": r.processed,
                "succeeded": r.succeeded,
                "unrelated": r.unrelated,
                "uncertain": r.uncertain,
                "audit_passed": r.audit_passed,
                "audit_blocked": r.audit_blocked,
                "failed": r.failed,
                "skipped": r.skipped,
                "error": r.error,
                "created_at": r.created_at.isoformat(),
            }
            for r in rows
        ]


def _handle_vision_single(job: dict[str, Any]):
    mode = job.get("payload", {}).get("mode", "pipeline")
    res = process_asset_pipeline(job["asset_id"], mode=mode, job_id=job["id"])
    jobs.progress(1)
    return "completed", "", res


def _handle_vision_batch(job: dict[str, Any]):
    ai_batch_id = job["payload"]["ai_batch_id"]
    asset_ids = job["payload"]["asset_ids"]
    mode = job["payload"].get("mode", "pipeline")
    for idx, aid in enumerate(asset_ids, 1):
        with db_session() as db:
            bj = db.get(AiBatchJob, ai_batch_id)
            if not bj or bj.status == "cancelled":
                return "cancelled", "已停止批量 AI 任务", None
        outcome_col = "skipped"
        extra_passed = False
        try:
            res = process_asset_pipeline(aid, mode=mode, job_id=job["id"])
            st = res.get("ai_stage_state") or res.get("audit_status")
            if st in {"unrelated", "uncertain"}:
                outcome_col = st
            elif st in {"audit_passed", "passed"}:
                outcome_col = "succeeded"
                extra_passed = True
            elif st in {"audit_blocked", "blocked"}:
                outcome_col = "audit_blocked"
            else:
                outcome_col = "succeeded"
        except Exception:
            outcome_col = "failed"
        with db_session() as db:
            bj = db.get(AiBatchJob, ai_batch_id)
            if bj:
                bj.processed += 1
                setattr(bj, outcome_col, getattr(bj, outcome_col) + 1)
                if extra_passed:
                    bj.audit_passed += 1
                bj.updated_at = utcnow()
        jobs.progress(idx)
    with db_session() as db:
        bj = db.get(AiBatchJob, ai_batch_id)
        if bj and bj.status == "running":
            bj.status = "completed"
            bj.updated_at = utcnow()
    return "completed", "", {"ai_batch_id": ai_batch_id}


def analyze_image_bytes(
    raw_bytes: bytes,
    *,
    filename: str = "",
    mode: Literal["pipeline", "audit"] = "pipeline",
    target_subject: str = "",
    annotation: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Stateless vision pipeline for uploaded image bytes (returns 7 CSV fields + audit info)."""
    vis_settings = None if mode == "audit" else _vision_model_settings()
    aud_settings = _audit_model_settings()

    if not raw_bytes:
        raise BusinessError(400, "上传图片为空")
    sha256 = hashlib.sha256(raw_bytes).hexdigest()
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            fmt = (img.format or "").upper()
            width, height = img.size
            img.verify()
    except Exception as exc:
        raise BusinessError(400, f"无效的图片文件：{exc}") from exc

    ext = "png" if fmt == "PNG" else "jpg"
    record_id = sha256[:16]
    clean_file = filename.strip() or f"{record_id}.{ext}"
    encoded_1600 = _encode_image_bytes(raw_bytes, edge=1600, quality=88)
    context: dict[str, Any] = {}
    if target_subject.strip():
        context["subject"] = target_subject.strip()
    if clean_file:
        context["raw_title"] = clean_file[:200]

    if mode == "audit":
        ann_in = annotation or {}
        kp = str(ann_in.get("knowledge_point") or "").strip()
        desc = str(ann_in.get("description") or "").strip()
        if not kp or kp == "待生成" or not desc:
            raise BusinessError(422, "请先填写主知识点与知识点描述再发起模型审核")
        discipline = str(ann_in.get("discipline") or "待分类").strip() or "待分类"
        subfield = str(ann_in.get("subfield") or "待分类").strip() or "待分类"
        image_type = str(ann_in.get("image_type") or "专业图像").strip() or "专业图像"
        image_issue = str(ann_in.get("image_issue") or "").strip()
        audit_res = _run_audit_encoded(
            encoded_1600,
            context,
            {
                "discipline": discipline,
                "subfield": subfield,
                "image_type": image_type,
                "knowledge_point": kp,
                "description": desc,
                "image_issue": image_issue,
            },
            aud_settings,
        )
        return {
            "id": record_id,
            "file": clean_file,
            "width": width,
            "height": height,
            "discipline": discipline,
            "subfield": subfield,
            "image_type": image_type,
            "knowledge_point": kp,
            "description": desc,
            "image_issue": image_issue,
            "supported": True,
            "ai_stage_state": "audit_passed" if audit_res["passed"] else "audit_blocked",
            "ai_reason": "",
            "audit_status": "passed" if audit_res["passed"] else "blocked",
            "audit_summary": audit_res["summary"],
            "audit_issues": audit_res["blocking_issues"],
        }

    assert vis_settings is not None
    encoded_1024 = _encode_image_bytes(raw_bytes, edge=1024, quality=78)
    scr = _run_screening_with_fallback(encoded_1024, context, vis_settings)
    if scr["relevance"] != "related":
        return {
            "id": record_id,
            "file": clean_file,
            "width": width,
            "height": height,
            "discipline": "待分类",
            "subfield": "待分类",
            "image_type": "",
            "knowledge_point": "",
            "description": "",
            "image_issue": "",
            "supported": False,
            "ai_stage_state": scr["relevance"],
            "ai_reason": scr["reason"],
            "audit_status": "pending",
            "audit_summary": "",
            "audit_issues": [],
        }

    subject = scr["subject"]
    image_type = scr["image_type"] or "专业图像"
    gen_context = _effective_subject_context(context, detected_subject=subject)
    try:
        gen = _run_generation_encoded(encoded_1600, gen_context, vis_settings, subject=subject, image_type=image_type)
    except _UnsupportedImage as exc:
        return {
            "id": record_id,
            "file": clean_file,
            "width": width,
            "height": height,
            "discipline": "待分类",
            "subfield": "待分类",
            "image_type": "",
            "knowledge_point": "",
            "description": "",
            "image_issue": exc.image_issue,
            "supported": False,
            "ai_stage_state": "uncertain",
            "ai_reason": exc.reason,
            "audit_status": "pending",
            "audit_summary": "",
            "audit_issues": [],
        }

    audit_res = _run_audit_encoded(encoded_1600, gen_context, gen, aud_settings)
    if not audit_res["passed"]:
        try:
            gen = _run_generation_encoded(
                encoded_1600,
                gen_context,
                vis_settings,
                subject=subject,
                image_type=image_type,
                fix_context={
                    "blocking_issues": audit_res["blocking_issues"],
                    "fix_instruction": audit_res["fix_instruction"],
                    "draft": {
                        "knowledge_point": gen["knowledge_point"],
                        "description": gen["description"],
                        "image_issue": gen["image_issue"],
                    },
                },
            )
            audit_res = _run_audit_encoded(encoded_1600, gen_context, gen, aud_settings)
        except _UnsupportedImage as exc:
            return {
                "id": record_id,
                "file": clean_file,
                "width": width,
                "height": height,
                "discipline": "待分类",
                "subfield": "待分类",
                "image_type": "",
                "knowledge_point": "",
                "description": "",
                "image_issue": exc.image_issue,
                "supported": False,
                "ai_stage_state": "uncertain",
                "ai_reason": exc.reason,
                "audit_status": "pending",
                "audit_summary": "",
                "audit_issues": [],
            }
        except Exception:
            pass

    return {
        "id": record_id,
        "file": clean_file,
        "width": width,
        "height": height,
        "discipline": gen["discipline"],
        "subfield": gen["subfield"],
        "image_type": gen["image_type"],
        "knowledge_point": gen["knowledge_point"],
        "description": gen["description"],
        "image_issue": gen["image_issue"],
        "supported": True,
        "ai_stage_state": "audit_passed" if audit_res["passed"] else "audit_blocked",
        "ai_reason": "",
        "audit_status": "passed" if audit_res["passed"] else "blocked",
        "audit_summary": audit_res["summary"],
        "audit_issues": audit_res["blocking_issues"],
    }


def register_jobs() -> None:
    jobs.register("vision_pipeline", _handle_vision_single)
    jobs.register("vision_audit", _handle_vision_single)
    jobs.register("vision_batch", _handle_vision_batch)
