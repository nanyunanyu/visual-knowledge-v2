"""Autonomous web search discovery aligned directly with the Sites ledger."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any
from uuid import uuid4


from pydantic import BaseModel, Field
from sqlalchemy import func, select

from .. import config, constants, jobs, model_settings, prompts
from ..collection import runner
from ..db import advisory_lock, db_session, utcnow
from ..db.models import AssetAnnotation, DiscoveryCandidate, DiscoveryJob, Site, SiteAlias
from ..errors import BusinessError
from ..llm import client as llm_client
from ..sites import service as site_service, url_utils
from ..usage import usage_context

EMPTY_ROUNDS_TO_STOP = 3


def _conn_digest(target: model_settings.ResolvedModel) -> str:
    conn = target.require_connection("main")
    fields = (conn.base_url, conn.api_key, target.upstream_id, target.reasoning_effort)
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def discovery_config() -> dict[str, Any]:
    try:
        verified = config.get_setting("discovery.search_verified") == _conn_digest(model_settings.resolve("main"))
    except BusinessError:
        verified = False
    return {
        "search_verified": verified,
        "subjects": list(constants.VISION_CATEGORIES),
        "categories": {k: list(v) for k, v in constants.VISION_SUBJECTS.items()},
    }


def web_search(
    prompt: str, *, target: model_settings.ResolvedModel | None = None,
) -> tuple[dict[str, str], list[dict[str, Any]]]:
    target = target or model_settings.resolve("main")
    conn = target.require_connection("main")
    body = {
        "model": target.upstream_id,
        "input": prompt,
        "tools": [{"type": "web_search"}],
        "tool_choice": "required",
        "max_output_tokens": 8000,
        "include": ["web_search_call.action.sources"],
        "store": False,
        "reasoning": {"effort": target.reasoning_effort},
    }
    with usage_context(connection=conn):
        res = llm_client.provider_request(conn.base_url + "/responses", conn.api_key, "Agent 网页搜索", body, timeout=120)
    output = res.get("output") or []
    sources: dict[str, str] = {}
    texts: list[str] = []
    completed = False

    def add_url(raw: Any) -> None:
        if isinstance(raw, str):
            try:
                sources.setdefault(url_utils.normalized_url(raw), url_utils.normalized_url(raw, strip_tracking=False))
            except ValueError:
                pass

    for item in output:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "web_search_call" and item.get("status") == "completed":
            completed = True
            action = item.get("action")
            if isinstance(action, dict):
                for s in action.get("sources") or []:
                    if isinstance(s, dict):
                        add_url(s.get("url"))
        if item.get("type") == "message":
            for part in item.get("content") or []:
                if isinstance(part, dict) and part.get("type") == "output_text":
                    if isinstance(part.get("text"), str):
                        texts.append(part["text"])
                    for ann in part.get("annotations") or []:
                        if isinstance(ann, dict) and ann.get("type") == "url_citation":
                            add_url(ann.get("url"))
    if not completed:
        raise BusinessError(502, "模型网关未执行 web_search 工具，请检查主 Agent 配置")

    candidates: list[dict[str, Any]] = []
    joined = "\n".join(texts)
    for m in re.finditer(r'\{\s*"candidates"\s*:', joined):
        try:
            parsed, _ = json.JSONDecoder().raw_decode(joined[m.start() :])
            if isinstance(parsed.get("candidates"), list):
                candidates = [c for c in parsed["candidates"] if isinstance(c, dict)]
                break
        except ValueError:
            continue
    return sources, candidates


def test_search() -> dict[str, Any]:
    target = model_settings.resolve("main")
    sources, _ = web_search("用网页搜索查找 NASA 或 Smithsonian 的一个公开教育图像集合，返回出处网址。", target=target)
    if not sources:
        raise BusinessError(502, "网页搜索未返回可用出处")
    config.set_setting("discovery.search_verified", _conn_digest(target))
    return {"ok": True, "sources": len(sources), "search_verified": True}


class DiscoveryCreateInput(BaseModel):
    name: str = Field(default="", max_length=200)
    discipline: str = Field(default="", max_length=100)
    topic: str = Field(default="", max_length=200)
    target_sites: int = Field(default=3, ge=1, le=50)
    target_images: int = Field(default=0, ge=0, le=1_000_000)
    prefer_ledger: bool = False
    auto_collect: bool = True
    auto_process_ai: bool = False


def create_discovery(payload: DiscoveryCreateInput) -> dict[str, Any]:
    if payload.discipline and payload.discipline not in constants.VISION_CATEGORIES:
        raise BusinessError(422, "请选择有效学科")
    if not discovery_config()["search_verified"]:
        raise BusinessError(409, "请先在设置页通过主 Agent 网页搜索检查")
    did = str(uuid4())
    with db_session() as db:
        dj = DiscoveryJob(
            id=did,
            name=payload.name.strip() or f"自主探索 · {payload.discipline or '学科缺口优先'}",
            discipline=payload.discipline,
            topic=payload.topic.strip(),
            target_sites=payload.target_sites,
            target_images=payload.target_images,
            prefer_ledger=payload.prefer_ledger,
            auto_collect=payload.auto_collect,
            auto_process_ai=payload.auto_process_ai,
            state="queued",
        )
        db.add(dj)
        db.flush()
        job_id = jobs.submit(db, "discovery_run", scope=f"discovery:{did}", discovery_id=did)
    return {"id": did, "job_id": job_id, "state": "queued"}


def list_discoveries(limit: int = 30) -> list[dict[str, Any]]:
    with db_session() as db:
        rows = db.scalars(select(DiscoveryJob).order_by(DiscoveryJob.created_at.desc()).limit(limit)).all()
        return [
            {
                "id": r.id,
                "name": r.name,
                "discipline": r.discipline,
                "topic": r.topic,
                "target_sites": r.target_sites,
                "target_images": r.target_images,
                "auto_collect": r.auto_collect,
                "auto_process_ai": r.auto_process_ai,
                "state": r.state,
                "search_rounds": r.search_rounds,
                "detail": r.detail,
                "error": r.error,
                "created_at": r.created_at.isoformat(),
            }
            for r in rows
        ]


def get_discovery(discovery_id: str) -> dict[str, Any]:
    with db_session() as db:
        r = db.get(DiscoveryJob, discovery_id)
        if not r:
            raise BusinessError(404, "探索任务不存在")
        cands = db.scalars(
            select(DiscoveryCandidate).where(DiscoveryCandidate.discovery_id == discovery_id).order_by(DiscoveryCandidate.ordinal)
        ).all()
        return {
            "id": r.id,
            "name": r.name,
            "discipline": r.discipline,
            "topic": r.topic,
            "target_sites": r.target_sites,
            "state": r.state,
            "search_rounds": r.search_rounds,
            "empty_rounds": r.empty_rounds,
            "detail": r.detail,
            "error": r.error,
            "candidates": [
                {"url": c.url, "origin_url": c.origin_url, "site_id": c.site_id, "state": c.state, "detail": c.detail}
                for c in cands
            ],
        }


def _priority_subjects(discipline: str) -> list[str]:
    if discipline:
        return [discipline]
    with db_session() as db:
        counts = dict(
            db.execute(
                select(AssetAnnotation.subfield, func.count()).where(AssetAnnotation.review_status != "rejected").group_by(AssetAnnotation.subfield)
            ).all()
        )
    return sorted(constants.PRIORITY_SUBJECTS, key=lambda s: (counts.get(s, 0), constants.PRIORITY_SUBJECTS.index(s)))


def run_discovery_job(discovery_id: str) -> dict[str, Any]:
    with db_session() as db:
        dj = db.get(DiscoveryJob, discovery_id)
        if not dj:
            raise BusinessError(404, "探索任务不存在")
        dj.state = "running"
        dj.updated_at = utcnow()
        discipline = dj.discipline
        topic = dj.topic
        target_sites = dj.target_sites
        target_images = dj.target_images
        auto_collect = dj.auto_collect
        auto_process_ai = dj.auto_process_ai

    subjects = _priority_subjects(discipline)
    accepted = 0
    rounds = 0
    empty_rounds = 0

    while accepted < target_sites and empty_rounds < EMPTY_ROUNDS_TO_STOP:
        subject = subjects[rounds % len(subjects)]
        rounds += 1
        with db_session() as db:
            known_urls = list(db.scalars(select(SiteAlias.normalized_url).limit(60)).all())
        prompt = prompts.render_prompt(
            "discovery_search",
            {"ledger_note": "跳过已经登记在 exclude 中的网址。"},
            suffix=(
                '\n只输出 JSON：{"candidates":[{"name":"集合名","url":"入口 URL","origin_url":"出处 URL"}]}。\n'
                + json.dumps({"dataset_requirements": prompts.dataset_criteria(), "subject": subject, "topic": topic, "round": rounds, "exclude": known_urls}, ensure_ascii=False)
            ),
        )
        sources, candidates = web_search(prompt)
        round_new = 0
        for item in candidates:
            if accepted >= target_sites:
                break
            raw_u, raw_o = item.get("url"), item.get("origin_url")
            if not isinstance(raw_u, str) or not isinstance(raw_o, str):
                continue
            try:
                norm_u = url_utils.normalized_url(raw_u)
                norm_o = url_utils.normalized_url(raw_o)
            except ValueError:
                continue
            if norm_u not in sources or norm_o not in sources:
                continue

            with db_session() as db:
                advisory_lock(db, "sites-catalog")
                if db.get(DiscoveryCandidate, (discovery_id, norm_u)):
                    continue
                existing_alias = db.get(SiteAlias, norm_u)
                if existing_alias:
                    db.add(DiscoveryCandidate(discovery_id=discovery_id, url=norm_u, origin_url=sources[norm_o], site_id=existing_alias.site_id, state="duplicate", detail="已登记在站点台账"))
                    continue
                site_id = str(uuid4())
                name = str(item.get("name") or url_utils.url_host(norm_u))[:150]
                site = Site(
                    id=site_id,
                    slug=url_utils.make_slug(name, f"{name}:{norm_u}:{site_id}"),
                    name=name,
                    entry_url=sources[norm_u],
                    canonical_url=norm_u,
                    origin_url=sources[norm_o],
                    category=constants.VISION_CATEGORIES[subject],
                    disciplines=[subject],
                    target_subject=subject,
                    target_topic=topic,
                    auto_process_ai=auto_process_ai,
                    collection_status="discovered",
                )
                db.add(site)
                db.flush()
                db.add(SiteAlias(normalized_url=norm_u, site_id=site_id))
                site_service.ensure_default_scope(db, site)
                db.add(DiscoveryCandidate(discovery_id=discovery_id, url=norm_u, origin_url=sources[norm_o], site_id=site_id, state="registered", detail="已加入站点台账"))
                round_new += 1
                accepted += 1

            if auto_collect:
                try:
                    run_info = runner.queue_site_collection(site_id, trigger_kind="discovery", target_images=target_images)
                    runner.execute_site_collection(run_info["run_id"])
                except Exception:
                    pass

        empty_rounds = 0 if round_new > 0 else empty_rounds + 1
        with db_session() as db:
            dj = db.get(DiscoveryJob, discovery_id)
            if dj:
                dj.search_rounds = rounds
                dj.empty_rounds = empty_rounds
                dj.updated_at = utcnow()

    with db_session() as db:
        dj = db.get(DiscoveryJob, discovery_id)
        if dj:
            dj.state = "completed"
            dj.detail = f"探索 {rounds} 轮，新发现并登记 {accepted} 个站点"
            dj.updated_at = utcnow()
    return {"discovery_id": discovery_id, "accepted": accepted, "rounds": rounds}


def _handle_discovery(job: dict[str, Any]):
    return "completed", "", run_discovery_job(job["discovery_id"])


def register_jobs() -> None:
    jobs.register("discovery_run", _handle_discovery)
