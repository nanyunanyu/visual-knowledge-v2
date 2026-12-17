"""Four-stage strict script verification (AST, multi-page, cursor resume, sample quality)."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import re
from collections.abc import Callable
from typing import Any
from uuid import uuid4

from PIL import Image
from sqlalchemy import select

from ..storage import get_storage

from .. import config, constants, jobs
from ..assets import quality as img_quality
from ..db import advisory_lock, db_session, utcnow
from ..db.models import Site, SiteAdapter, SiteScope
from ..errors import BusinessError
from ..sites import url_utils
from ..source_context import summarize_item_contexts
from . import sandbox_client, preparation


def _image_resource(url):
    # HTTP fragments never reach the media server. Keep SVG references and
    # synthetic element identities intact, as well as every query parameter.
    if isinstance(url, str) and url.startswith(("https://", "http://")) and "#" in url:
        base, _, fragment = url.partition("#")
        if (not fragment.startswith("element-")
                and re.search(r"\.(?:jpe?g|jpe|png|gif|webp|avif)$", base.split("?", 1)[0], re.IGNORECASE)):
            return base
    return url


def _item_identity(item: dict[str, Any]) -> str:
    stable = str(item.get("stable_id") or "").strip()
    if stable:
        return f"id:{stable}"
    raw_url = str(item.get("image_url") or item.get("source_url") or "").strip()
    if raw_url:
        try:
            return url_utils.url_key(raw_url)
        except ValueError:
            return raw_url
    return ""


def _check_samples(
    items: list[dict[str, Any]],
    *,
    options: dict[str, Any],
    creds_headers: dict[str, str],
    creds_cookies: str,
    limit: int = 5,
) -> list[dict[str, Any]]:
    dims = (
        (options["custom_long_edge"], options["custom_short_edge"])
        if options["resolution_mode"] == "custom"
        else constants.RESOLUTION_PRESETS.get(options["resolution_mode"])
    )
    max_bytes = options["max_image_mib"] * constants.MIB
    results: list[dict[str, Any]] = []
    seen_sha: set[str] = set()
    for item in items[: max(limit * 2, 10)]:
        if preparation.current():
            preparation.current().check()
        if len(results) >= limit:
            break
        image_url = str(item.get("image_url") or item.get("source_url") or "").strip()
        ev: dict[str, Any] = {
            "url": image_url,
            "page_url": str(item.get("page_url") or ""),
            "valid": False,
            "reason": "",
        }
        try:
            if item.get("capture_method") in sandbox_client.ELEMENT_METHODS:
                blob, mime = b"", ""
            elif item.get("artifact_b64"):
                mime = "image/png"
                blob = base64.b64decode(item["artifact_b64"])
            elif image_url:
                item_headers = (
                    item.get("request_headers")
                    if isinstance(item.get("request_headers"), dict)
                    else {}
                )
                blob, mime, _ = sandbox_client.fetch_media(
                    image_url,
                    headers={**creds_headers, **item_headers},
                    cookies=creds_cookies,
                    max_bytes=max_bytes,
                )
            else:
                raise ValueError("条目缺少 image_url")
            blob, provenance, _ = sandbox_client.prepare_media(
                item, blob, mime, limit=max_bytes, dims=dims, headers=creds_headers, cookies=creds_cookies)
            ev["capture_method"] = provenance["capture_method"]
            chk = img_quality.inspect_image(blob, minimum_resolution=dims)
            if chk.quality in {"reject", "below_resolution"}:
                raise ValueError(chk.note)
            if chk.sha256 in seen_sha:
                raise ValueError("与其它样本图片完全重复")
            seen_sha.add(chk.sha256)
            if preparation.current() and preparation.current().adapter_id:
                # Keep thumbnails outside the report; never embed originals or signed tokens.
                with Image.open(io.BytesIO(blob)) as sample:
                    sample.thumbnail((320, 240))
                    preview = io.BytesIO()
                    sample.convert("RGB").save(preview, format="JPEG", quality=86)
                thumb = preview.getvalue()
                storage = get_storage()
                ev["preview_key"] = storage.put_bytes(hashlib.sha256(thumb).hexdigest(), "jpg", thumb)
                ev["preview_backend"] = storage.backend_name
            ev.update(
                valid=True,
                width=chk.width,
                height=chk.height,
                quality=chk.quality,
                reason=chk.note,
            )
        except Exception as exc:
            ev["reason"] = config.redact_secrets(str(exc))[:300]
        results.append(ev)
    return results


def _scope_targets(
    db, site: Site, manifest: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    existing = db.scalars(
        select(SiteScope)
        .where(SiteScope.site_id == site.id)
        .order_by(SiteScope.scope_key)
    ).all()
    skipped = {s.scope_key for s in existing if s.status == "skipped"}
    targets = {
        s.scope_key: {
            "scope_key": s.scope_key,
            "label": s.label,
            "entry_url": s.entry_url,
            "estimated_items": s.estimated_items,
        }
        for s in existing
        if s.status != "skipped"
    }
    for raw in (manifest or {}).get("scopes", []):
        key = str(raw.get("scope_key") or "").strip()
        if key and key not in skipped and raw.get("entry_url"):
            targets[key] = {**targets.get(key, {}), **raw}
    if not targets and not existing:
        targets["default"] = {
            "scope_key": "default",
            "label": "默认入口",
            "entry_url": site.canonical_url or site.entry_url,
            "estimated_items": site.estimated_total,
        }
    result = []
    for sc in sorted(targets.values(), key=lambda s: s["scope_key"]):
        try:
            url = url_utils.normalized_url(
                str(sc["entry_url"]).strip(), strip_tracking=False
            )
        except ValueError as exc:
            raise BusinessError(422, f"栏目入口无效：{exc}") from exc
        sc["entry_url"] = url

        # AI-specified groups are refined with endpoint shape; different APIs cannot collapse.
        from urllib.parse import urlsplit

        p = urlsplit(url)
        route = re.sub(r"\d+", "#", p.path.rsplit("/", 1)[0])
        sc["family"] = (
            f"{p.netloc}{route}|{sc.get('structure_key') or 'unknown'}|{json.dumps(sc.get('extraction') or {}, sort_keys=True)}"
        )
        result.append(sc)
    return result


def target_fingerprint(site: Site, targets: list[dict[str, Any]]) -> str:
    payload = {
        "entry_url": site.entry_url,
        "canonical_url": site.canonical_url,
        "scopes": [
            {
                k: s.get(k)
                for k in (
                    "scope_key",
                    "entry_url",
                    "extraction",
                    "structure_key",
                    "probe_request",
                )
            }
            for s in targets
        ],
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def select_scopes(
    targets: list[dict[str, Any]], options: dict[str, Any]
) -> tuple[list[dict[str, Any]], list[str]]:
    ordered = sorted(
        targets, key=lambda s: (-int(s.get("estimated_items") or 0), s["scope_key"])
    )
    selected, families = [], set()
    for sc in ordered:
        if sc["family"] not in families:
            selected.append(sc)
            families.add(sc["family"])
    issues = []
    if len(selected) > options["verify_scope_limit"]:
        issues.append("栏目结构数量超过验收上限，覆盖证据不足")
        selected = selected[: options["verify_scope_limit"]]
    for sc in ordered:
        if len(selected) >= min(len(ordered), options["verify_scope_target"]):
            break
        if sc not in selected:
            selected.append(sc)
    if not selected:
        issues.append("没有可验收的有效栏目")
    return selected, issues


def _auto_rules(result: dict[str, Any]) -> dict[str, str]:
    """Conservative defaults for manual/repository scripts lacking authoring hints."""
    preview = result.get("json_preview")
    if preview:
        try:
            obj = json.loads(preview)
        except ValueError:
            return {}
        if isinstance(obj, list):
            path, rows = "", obj
        elif isinstance(obj, dict):
            path = next(
                (
                    k
                    for k in ("items", "results", "data", "records")
                    if isinstance(obj.get(k), list)
                ),
                "",
            )
            rows = obj.get(path, [])
        else:
            return {}
        sample = rows[0] if rows and isinstance(rows[0], dict) else {}
        image = next(
            (
                k
                for k in ("image_url", "original_url", "image", "url")
                if isinstance(sample.get(k), str)
            ),
            "image_url",
        )
        nxt = next(
            (
                k
                for k in ("next_page", "next_cursor", "next", "has_more")
                if isinstance(obj, dict) and k in obj
            ),
            "",
        )
        return {
            "kind": "json",
            "items_path": path,
            "image_path": image,
            "detail_path": "page_url",
            "description_path": "description",
            "next_path": nxt,
            "total_path": "total",
        }
    if result.get("images"):
        return {"kind": "html", "items_css": "img", "next_css": 'a[rel="next"]'}
    return {}


def _probe_scope(
    sc: dict[str, Any], creds: dict[str, Any]
) -> tuple[dict[str, Any], str]:
    ctx = preparation.current()
    assert ctx
    ctx.check()
    rules = sc.get("extraction") or {}
    ctx.consume("probes", stage="verification")
    req = sc.get("probe_request") or {}
    url = req.get("url") or sc["entry_url"]
    request_args = {
        "method": req.get("method") or "GET",
        "body": req.get("body") or None,
    }
    result = sandbox_client.probe_http(
        url,
        **request_args,
        headers=creds.get("headers") or {},
        cookies=creds.get("cookies") or "",
        extraction=rules,
    )
    rid = ctx.receipt("probe_http", url, result, "verification")
    if not rules:
        rules = _auto_rules(result)
        if rules:
            ctx.consume("probes", stage="verification")
            result = sandbox_client.probe_http(
                url,
                **request_args,
                headers=creds.get("headers") or {},
                cookies=creds.get("cookies") or "",
                extraction=rules,
            )
            rid = ctx.receipt("probe_http", url, result, "verification")
    if not result.get("extracted", {}).get("items") and (
        result.get("embedded_scripts") or result.get("extracted", {}).get("dynamic")
    ):
        ctx.consume("probes", stage="verification")
        result = sandbox_client.probe_browser(
            sc["entry_url"],
            headers=creds.get("headers") or {},
            cookies=creds.get("cookies") or "",
            extraction=rules,
        )
        rid = ctx.receipt("probe_browser", sc["entry_url"], result, "verification")
    result["_extraction_rules"] = rules
    return result, rid


def _execution_issue(result: dict[str, Any]) -> str:
    if (
        result.get("completion") != "complete"
        or result.get("errors")
        or not result.get("ok")
        or result.get("gates")
    ):
        return f"执行未完整结束：{result.get('completion') or 'missing_done'}"
    done = result.get("done")
    if (
        not isinstance(done, dict)
        or not isinstance(done.get("exhausted"), bool)
        or not isinstance(done.get("next_cursor"), str)
    ):
        return "缺少合法 done/exhausted/next_cursor"
    if done["exhausted"] and done["next_cursor"]:
        return "结束状态与后续游标矛盾"
    return ""


def _verify_scope(
    site_id: str,
    code: str,
    sc: dict[str, Any],
    options: dict[str, Any],
    *,
    cursor: str = "",
    progress_cb=None,
) -> dict[str, Any]:
    ctx = preparation.current()
    assert ctx
    creds = config.site_credentials(site_id)
    source, rid = _probe_scope(sc, creds)
    issues = []
    facts = source.get("extracted") or {}
    if not 200 <= int(source.get("status") or 0) < 400:
        issues.append("栏目探测未成功")
    if facts.get("error") or facts.get("truncated") or not facts.get("items"):
        issues.append("缺少可核对的栏目条目来源，需补充 extraction 或详情/API 探测")

    def run(cur):
        ctx.check()
        return sandbox_client.run_script(
            code,
            entry_url=sc["entry_url"],
            scope_key=sc["scope_key"],
            cursor=cur,
            max_pages=1,
            max_items=0,
            hard_item_limit=1000,
            mode="trial",
            max_image_bytes=options["max_image_mib"] * constants.MIB,
            headers=creds.get("headers") or {},
            cookies=creds.get("cookies") or "",
            timeout_seconds=60,
            verify_trial_samples=False,
        )

    if progress_cb:
        progress_cb(
            "verify_run1",
            f"正在验收栏目「{sc.get('label') or sc['scope_key']}」首轮页面",
            None,
            None,
            None,
        )
    first = run(cursor)
    issue = _execution_issue(first)
    if issue:
        issues.append(issue)
    items = [e for e in first.get("events", []) if e.get("event") == "item"]
    done = first.get("done") or {}
    if not items:
        issues.append("首轮没有图片条目")
    if progress_cb:
        progress_cb(
            "verify_samples", "正在核对样图下载、清晰度和来源对应关系", None, None, None
        )
    checks = _check_samples(
        items,
        options=options,
        creds_headers=creds.get("headers") or {},
        creds_cookies=creds.get("cookies") or "",
    )
    valid = sum(bool(c.get("valid")) for c in checks)
    minimum = 1 if facts.get("terminal") and facts.get("count") == 1 else 2
    if valid < minimum:
        issues.append(f"有效且不同的样图不足 {minimum} 张")

    source_items = facts.get("items") or []
    source_images = {_image_resource(i["image_url"]) for i in source_items if i.get("image_url")}

    def matches(src, output):
        if not src.get("selector") and output.get("capture_method") in sandbox_client.ELEMENT_METHODS:
            return False
        if src.get("selector"):
            return (src["selector"] == output.get("selector") and src["index"] == output.get("index", 0)
                    and src["page_url"] == output.get("page_url")
                    and output.get("capture_method") == source["_extraction_rules"].get("capture_method")
                    and src["image_url"] == output.get("image_url"))
        if src.get("record_id"):
            return (src["record_id"] == str(output.get("stable_id")) and
                    src.get("image_url") == output.get("image_url") and
                    (not src.get("page_url") or src["page_url"] == output.get("page_url")))
        if src.get("image_url") and _image_resource(src["image_url"]) == _image_resource(
            output.get("image_url") or output.get("source_url")
        ):
            return True
        detail = src.get("page_url")
        return bool(
            detail and detail != sc["entry_url"] and output.get("page_url") == detail
        )

    if not any(src.get("selector") for src in source_items) and any(
            item.get("capture_method") in sandbox_client.ELEMENT_METHODS for item in items):
        issues.append("元素采集缺少独立的页面定位证据")
    if any(src.get("record_id") or src.get("selector") for src in source_items):
        if any(not any(matches(src, item) for src in source_items) for item in items):
            issues.append("输出条目 ID、定位或原图与来源不符")
    missing = [src for src in source_items if not any(matches(src, i) for i in items)]
    if missing:
        issues.append(
            f"来源中有 {len(missing)} 个图片条目未对应输出（或仍需详情原图证据）"
        )
    # Verify full-resolution/detail transformations against independently probed detail pages.
    extra = [i for i in items[:5] if _image_resource(i.get("image_url")) not in source_images]
    source_details = {i.get("page_url") for i in source_items if i.get("page_url")}
    detail_descriptions = {}
    for item in extra:
        detail_url = item.get("page_url")
        if not detail_url or detail_url not in source_details:
            issues.append("样图未对应来源图片或详情页")
            continue
        ctx.consume("probes", stage="verification")
        detail = sandbox_client.probe_http(
            detail_url,
            headers=creds.get("headers") or {},
            cookies=creds.get("cookies") or "",
        )
        ctx.receipt("probe_http", detail_url, detail, "verification_detail")
        for image in detail.get("images", []):
            if (image.get("src") or image.get("url")) == item.get(
                "image_url"
            ) and image.get("description"):
                detail_descriptions[item["image_url"]] = image["description"]
        detail_json = None
        try:
            detail_json = json.loads(detail.get("json_preview") or "null")
            if (
                isinstance(detail_json, dict)
                and detail_json.get("image_url") == item.get("image_url")
                and isinstance(detail_json.get("description"), str)
            ):
                detail_descriptions[item["image_url"]] = detail_json["description"]
        except ValueError:
            pass
        from urllib.parse import urljoin

        links = (
            {x.get("url") for x in detail.get("images", [])}
            | {x.get("url") for x in detail.get("links", [])}
            | set(detail.get("meta_images", []))
        )
        links |= {x.get("src") for x in detail.get("images", [])}
        if isinstance(detail_json, dict) and isinstance(
            detail_json.get("image_url"), str
        ):
            links.add(detail_json["image_url"])
        if detail.get("image_info", {}).get("valid") and detail.get(
            "final_url"
        ) == item.get("image_url"):
            links.add(item["image_url"])
        if item.get("image_url") not in {urljoin(detail_url, u) for u in links if u}:
            issues.append("详情页未证实样图原图链接")
    desc_stats = summarize_item_contexts(items)
    independently_described = {
        s.get("image_url"): s.get("description")
        for s in source_items
        if s.get("image_url") and s.get("description")
    }
    independently_described.update(detail_descriptions)
    for observed in source.get("images", []):
        if observed.get("description"):
            independently_described[observed.get("src") or observed.get("url")] = (
                observed["description"]
            )

    def same_description(a, b):
        return (
            re.sub(r"\s+", " ", str(a or "")).strip()[:1000]
            == re.sub(r"\s+", " ", str(b or "")).strip()[:1000]
        )

    for src in source_items[:5]:
        matched_items = [i for i in items if matches(src, i)]
        if src.get("description") and not any(
            i.get("description")
            and (i.get("description_meta") or {}).get("source_url")
            and (
                same_description(i["description"], src["description"])
                or same_description(
                    i["description"], detail_descriptions.get(i.get("image_url"))
                )
            )
            for i in matched_items
        ):
            issues.append("来源逐图说明缺失或对应关系不符")
    for i in items[:5]:
        if i.get("description"):
            meta = i.get("description_meta") or {}
            if str(i.get("description") or "")[:1000] != str(
                independently_described.get(i.get("image_url")) or ""
            )[:1000] and not any(
                s.get("description") == str(i.get("description") or "")[:1000]
                and matches(s, i)
                for s in source_items
            ):
                issues.append("输出说明缺少独立来源对应证据")
            if meta.get("source_url") not in {
                i.get("page_url"),
                sc["entry_url"],
                source.get("final_url"),
            } or meta.get("match_method") not in {
                "same_figure",
                "same_detail",
                "same_api_record",
                "same_item",
                "same_image",
            }:
                issues.append("说明缺少可信的逐图对应元数据")

    resume = {"tested": False, "passed": False, "reason": "尚未证明分页推进或终止"}
    second_items = []
    nxt = str(done.get("next_cursor") or "")
    if not issue and not done.get("exhausted") and nxt and nxt != cursor:
        if progress_cb:
            progress_cb(
                "verify_cursor", "正在验证下一页游标和新增条目", None, None, None
            )
        second = run(nxt)
        second_items = [e for e in second.get("events", []) if e.get("event") == "item"]
        second_issue = _execution_issue(second)
        new_keys = (
            {_item_identity(i) for i in second_items}
            - {_item_identity(i) for i in items}
            - {""}
        )
        d2 = second.get("done") or {}
        reason = second_issue or (
            "续采没有新增条目"
            if not new_keys
            else (
                "续采游标未推进"
                if d2.get("next_cursor") in {nxt, cursor} and not d2.get("exhausted")
                else ""
            )
        )
        if not reason:
            pages2 = [
                e
                for e in second.get("events", [])
                if e.get("event") == "page" and e.get("url")
            ]
            if not pages2:
                reason = "续采未报告实际页面"
            else:
                event = pages2[0]
                independent, _ = _probe_scope(
                    {
                        **sc,
                        "entry_url": event["url"],
                        "extraction": source.get("_extraction_rules"),
                        "probe_request": {
                            "url": event["url"],
                            "method": event.get("request_method") or "GET",
                            "body": event.get("request_body") or "",
                        },
                    },
                    creds,
                )
                facts2 = independent.get("extracted") or {}
                observed2 = {
                    _image_resource(s.get("image_url"))
                    for s in facts2.get("items", [])
                    if s.get("image_url")
                }
                output2 = {_image_resource(i.get("image_url")) for i in second_items}
                if (
                    facts2.get("truncated")
                    or not facts2.get("items")
                    or not 200 <= int(independent.get("status") or 0) < 400
                ):
                    reason = "缺少续采页面的独立来源证据"
                elif any(src.get("record_id") or src.get("selector") for src in facts2["items"]) and (
                    len(facts2["items"]) != len(second_items) or
                    any(not any(matches(src, i) for i in second_items) for src in facts2["items"])
                ):
                    reason = "续采记录 ID 或图片对应关系不符"
                elif observed2 and not observed2.issubset(output2):
                    reason = "续采条目未覆盖对应来源页面"
                elif d2.get("exhausted") and (
                    not facts2.get("terminal")
                    or facts2.get("count") != len(second_items)
                ):
                    reason = "续采声明结束但来源未证实终止"
        resume = {
            "tested": True,
            "passed": not bool(reason),
            "reason": reason or f"续采新增 {len(new_keys)} 条，且来源页面已核对",
        }
    elif not issue and done.get("exhausted"):
        terminal = (
            bool(facts.get("terminal"))
            and not missing
            and int(facts.get("count") or 0) == len(items)
        )
        resume = {
            "tested": True,
            "passed": terminal,
            "reason": "来源独立证实终止且条目对应"
            if terminal
            else "exhausted=True 缺少来源终止或完整条目依据",
        }
    if not resume["passed"]:
        issues.append(resume["reason"])
    pages = {
        str(e.get("url"))
        for e in first.get("events", [])
        if e.get("event") == "page" and e.get("url")
    }
    if not pages:
        issues.append("脚本未报告实际页面")
    return {
        "scope_key": sc["scope_key"],
        "label": sc.get("label", ""),
        "entry_url": sc["entry_url"],
        "evidence_id": rid,
        "passed": not issues,
        "issues": list(dict.fromkeys(issues)),
        "completion": first.get("completion"),
        "skipped_missing": facts.get("skipped_missing", 0),
        "run1_items": len(items),
        "run1_pages": len(pages),
        "run1_exhausted": bool(done.get("exhausted")),
        "run1_next_cursor": nxt,
        "run2_items": len(second_items),
        "sample_checks": checks,
        "valid_sample_count": valid,
        "description_stats": desc_stats,
        "cursor_resume_check": resume,
    }


@preparation.prepared
def dry_run_verify_script(
    site_id: str,
    *,
    script_code: str,
    entry_url: str | None = None,
    scope_key: str = "default",
    cursor: str = "",
    progress_cb: Callable[..., None] | None = None,
    manifest: dict[str, Any] | None = None,
    full: bool = False,
    batch_keys: list[str] | None = None,
    baseline: dict | None = None,
) -> dict[str, Any]:
    sandbox_client.validate_script(script_code)
    ctx = preparation.current()
    assert ctx
    ctx.phase = "verification" if batch_keys is None else "expansion"
    with db_session() as db:
        site = db.get(Site, site_id)
        if not site or site.deleted_at is not None:
            raise BusinessError(404, "站点不存在")
        targets = _scope_targets(db, site, manifest)
        fingerprint = target_fingerprint(site, targets)
    planned = {s["scope_key"] for s in (manifest or {}).get("scopes", []) if s.get("scope_key")}
    selected, issues = select_scopes([s for s in targets if not planned or s["scope_key"] in planned], ctx.options)
    prior = []
    if batch_keys is not None and full:
        by_key = {sc["scope_key"]: sc for sc in targets}
        selected = [by_key[key] for key in batch_keys if key in by_key]
        issues = []
        if baseline:
            if (baseline["script_sha256"] != hashlib.sha256(script_code.encode()).hexdigest()
                    or baseline["policy_version"] != preparation.POLICY_VERSION
                    or not baseline["full_verification"]):
                raise BusinessError(409, "脚本或策略变更，必须重新验收")
            # Only additive changes are permitted between batches.
            for row in baseline["scope_results"]:
                sc = by_key.get(row["scope_key"])
                if not sc or row.get("fingerprint") != target_fingerprint(site, [sc]):
                    raise BusinessError(409, "栏目规则已变化，请重新验收")
                if row["scope_key"] not in batch_keys:
                    prior.append(row)
    warnings = []
    if full and selected and issues:
        warnings, issues = issues, []
    if not full:
        issues = []
        target = next((s for s in targets if s["scope_key"] == scope_key), {})
        selected = [{
            **target, "scope_key": scope_key, "label": "指定试跑",
            "entry_url": entry_url or target.get("entry_url") or site.entry_url,
        }]
        if entry_url:
            selected[0].pop("probe_request", None)
    rows = list(prior)
    for sc in selected:
        if batch_keys is not None:
            from .coverage import requested
            if requested(ctx) or not ctx.remaining_probes("verification") or ctx.remaining() < 2:
                break
        try:
            rows.append(
                _verify_scope(
                    site_id,
                    script_code,
                    sc,
                    ctx.options,
                    cursor=cursor if not full else "",
                    progress_cb=progress_cb,
                )
            )
        except jobs.repository.LeaseLost:
            raise
        except Exception as exc:
            rows.append(
                {
                    "scope_key": sc["scope_key"],
                    "entry_url": sc["entry_url"],
                    "passed": False,
                    "issues": [str(getattr(exc, "detail", exc))],
                }
            )
            if batch_keys is not None and (not ctx.remaining_probes("verification") or getattr(exc, "status_code", None) == 408):
                rows.pop()
                break
            if getattr(exc, "status_code", None) == 408:
                issues.append("达到任务时间预算，验收未完成")
                break
        rows[-1]["fingerprint"] = target_fingerprint(site, [sc])
        ctx.verification = {
            "scope_results": rows,
            "issues": issues,
            "total_scopes": len(targets),
            "selected_scopes": len(selected) + len(prior),
        }
        ctx.persist()
    passed = (
        bool(rows)
        and len(rows) == len(selected) + len(prior)
        and all(r["passed"] for r in rows)
        and not issues
    )
    verified = {r["scope_key"]: r["entry_url"] for r in rows if r.get("passed")}
    passed = passed and len(verified) == len(targets)
    # Preserve old top-level report fields for existing clients, with the multi-scope result authoritative.
    report = {
        **(rows[0] if rows else {}),
        "schema_version": 2,
        "policy_version": preparation.POLICY_VERSION,
        "allowed_scope_keys": list(verified),
        "pending_scope_keys": [s["scope_key"] for s in targets if s["scope_key"] not in verified],
        "coverage_warnings": warnings,
        "script_sha256": hashlib.sha256(script_code.encode()).hexdigest(),
        "target_fingerprint": fingerprint,
        "full_verification": full,
        "ast_ok": True,
        "scope_results": rows,
        "issues": issues,
        "total_scopes": len(targets),
        "selected_scopes": len(selected) + len(prior),
        "verified_scopes": sum(r["passed"] for r in rows),
        "untested_scopes": [s["scope_key"] for s in targets if s["scope_key"] not in {row["scope_key"] for row in rows}],
        "verification_status": "verified"
        if passed
        else "partial" if full and verified and not issues
        else ("suspect" if any(r.get("valid_sample_count") for r in rows) else "draft"),
    }
    ctx.verification = report
    ctx.persist()
    return report


def require_activation(db, site: Site, ad: SiteAdapter) -> None:
    jobs.verify_lease(db)
    report = ad.verification_report_json or {}
    sha = hashlib.sha256(ad.script_code.encode()).hexdigest()
    if (
        not ad.enabled
        or ad.verification_policy_version != preparation.POLICY_VERSION
        or ad.verification_status not in {"verified", "partial"}
        or report.get("policy_version") != preparation.POLICY_VERSION
        or not report.get("full_verification")
        or report.get("script_sha256") != sha
        or ad.script_sha256 != sha
    ):
        raise BusinessError(409, "此版本尚未通过当前完整验收，请先复验")
    targets = _scope_targets(db, site, ad.manifest_json)
    if report.get("target_fingerprint") != target_fingerprint(site, targets):
        raise BusinessError(409, "入口或栏目已变化，请重新验收此版本")
    allowed = {row["scope_key"] for row in report.get("scope_results", []) if row.get("passed")}
    if not allowed or allowed != set(report.get("allowed_scope_keys", [])) or report.get("issues"):
        raise BusinessError(409, "验收证据不足，不能激活")
    ctx = preparation.current()
    if ctx:
        ctx.check()
        if site.active_adapter_id != ctx.initial_active_adapter_id:
            raise BusinessError(409, "当前活动版本已变化，请重新确认激活")


def eligible(sc: SiteScope, adapter: SiteAdapter) -> bool:
    allowed = adapter.verified_scopes
    return sc.status != "skipped" and (allowed is None or allowed.get(sc.scope_key) == sc.entry_url)


def activate_verified(db, site: Site, ad: SiteAdapter, *, manual=False) -> bool:
    require_activation(db, site, ad)
    report = ad.verification_report_json
    allowed = set(report["allowed_scope_keys"])
    current = db.get(SiteAdapter, site.active_adapter_id) if site.active_adapter_id else None
    scopes = db.scalars(select(SiteScope).where(SiteScope.site_id == site.id)).all()
    if current and not manual:
        previous = set(current.verified_scopes) if current.verified_scopes is not None else {s.scope_key for s in scopes if eligible(s, current)}
        if (not previous or not previous.issubset(allowed)
                or (ad.verification_status == "partial" and not ad.manifest_json.get("scopes"))):
            return False
    targets = _scope_targets(db, site, ad.manifest_json)
    urls = {s["scope_key"]: s["entry_url"] for s in targets if s["scope_key"] in allowed}
    for sc in scopes:
        if sc.scope_key in urls and sc.entry_url != urls[sc.scope_key] and (sc.cursor or sc.pages_scanned):
            raise BusinessError(409, "栏目入口变化且已有采集进度，请先确认并重置该栏目断点")
    apply_manifest(db, site, ad.manifest_json, allowed)
    ad.verified_scopes = urls
    site.active_adapter_id = ad.id
    site.collection_status = "script_ready"
    site.access_block_reason = site.last_error = site.exhaustion_reason = ""
    site.needs_coverage_check = ad.verification_status == "partial"
    return True


def apply_manifest(db, site: Site, manifest: dict[str, Any], allowed=None) -> None:
    existing = {
        s.scope_key: s
        for s in db.scalars(select(SiteScope).where(SiteScope.site_id == site.id)).all()
    }
    for raw in manifest.get("scopes", []):
        key = str(raw.get("scope_key") or "")
        if not key or not raw.get("entry_url"):
            continue
        url = url_utils.normalized_url(raw["entry_url"], strip_tracking=False)
        if key in existing:
            if allowed is not None and key not in allowed:
                continue
            sc = existing[key]
            sc.label = str(raw.get("label") or key)[:200]
            sc.entry_url = url
            sc.estimated_items = max(0, int(raw.get("estimated_items") or 0))
            sc.updated_at = utcnow()
        else:
            db.add(
                SiteScope(
                    id=str(uuid4()),
                    site_id=site.id,
                    scope_key=key[:150],
                    label=str(raw.get("label") or key)[:200],
                    entry_url=url,
                    estimated_items=max(0, int(raw.get("estimated_items") or 0)),
                    status="pending",
                )
            )
    site.estimated_total = max(
        site.estimated_total, int(manifest.get("estimated_total") or 0)
    )
    site.extra_hosts = sorted(
        set(site.extra_hosts + list(manifest.get("media_hosts") or []))
    )


@preparation.prepared
def verify_and_save_script(
    site_id: str,
    *,
    script_code: str,
    strategy_summary: str,
    origin: str = "agent_generated",
    manifest: dict[str, Any] | None = None,
    fallback_script: str = "",
    activate_on_pass: bool = True,
    progress_cb: Callable[..., None] | None = None,
    existing_adapter_id: str | None = None,
    batch_keys: list[str] | None = None,
    baseline: dict | None = None,
) -> dict[str, Any]:
    # Save a reviewable candidate before network verification; failed and timed-out versions survive.
    from ..sites.adapters import save_adapter_version

    ctx = preparation.current()
    assert ctx
    if origin == "agent_generated" and not existing_adapter_id:
        existing_adapter_id = ctx.candidates.get(hashlib.sha256(script_code.strip().encode()).hexdigest())
    if existing_adapter_id:
        with db_session() as db:
            ad = db.get(SiteAdapter, existing_adapter_id)
            if not ad or ad.site_id != site_id or ad.script_code != script_code:
                raise BusinessError(409, "复验版本不匹配")
        candidate = {"id": ad.id, "version": ad.version}
    else:
        candidate = save_adapter_version(
            site_id,
            script_code=script_code,
            strategy_summary=strategy_summary,
            origin=origin,
            manifest=manifest,
        )
    ctx.adapter_id = candidate["id"]
    ctx.manifest = manifest or {}
    ctx.persist()
    report = dry_run_verify_script(
        site_id,
        script_code=script_code,
        manifest=manifest,
        full=True,
        batch_keys=batch_keys,
        baseline=baseline,
        progress_cb=progress_cb,
    )
    status = report["verification_status"]
    with db_session() as db:
        advisory_lock(db, f"site:{site_id}")
        jobs.verify_lease(db)
        site = db.get(Site, site_id)
        ad = db.get(SiteAdapter, candidate["id"])
        if not site or site.deleted_at is not None or not ad:
            raise BusinessError(404, "站点或候选脚本不存在")
        if batch_keys is None and origin == "agent_generated" and site.active_adapter_id != ad.id:
            ad.manifest_json = manifest or {}
        if batch_keys is not None:
            if (site.active_adapter_id != ctx.initial_active_adapter_id or not ad.enabled
                    or ad.script_code != script_code or ad.script_sha256 != report["script_sha256"]
                    or target_fingerprint(site, _scope_targets(db, site, manifest)) != report["target_fingerprint"]):
                raise BusinessError(409, "站点或版本变化，已停止补验")
            if site.active_adapter_id == ad.id and not set(ad.verified_scopes or {}).issubset(report["allowed_scope_keys"]):
                raise BusinessError(409, "禁止缩小活动版本覆盖范围")
            ad.manifest_json = manifest
        ad.strategy_summary = strategy_summary.strip()[:1000] or ad.strategy_summary
        ad.verification_status = status
        ad.verification_policy_version = preparation.POLICY_VERSION
        ad.verification_report_json = preparation.compact(report, complete=True)
        active = False
        if activate_on_pass and status in {"verified", "partial"}:
            active = activate_verified(db, site, ad)
            if active:
                ctx.initial_active_adapter_id = ad.id
        if status != "verified":
            site.needs_coverage_check = True
        site.updated_at = utcnow()
        return {
            "adapter_id": ad.id,
            "version": ad.version,
            "verification_status": status,
            "activated": active,
            "report": report,
            "site_status": site.collection_status,
            "stop_reason": ("覆盖范围变化，请手动确认切换" if activate_on_pass and not active and status in {"verified", "partial"}
                            else "部分栏目已通过，其余待核查" if status == "partial"
                            else "" if status == "verified" else "候选未通过验收，请查看栏目缺项"),
        }
