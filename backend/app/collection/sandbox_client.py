"""HTTP client and test fallback wrapper for the isolated script-sandbox."""
from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path
from typing import Any

import httpx

from .. import config
from ..db import utcnow
from ..jobs import repository as job_repo

_BACKEND_DIR = Path(__file__).resolve().parents[2]
_SANDBOX_ROOT = _BACKEND_DIR / "sandbox_runner"


def _runner():
    if str(_BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(_BACKEND_DIR))
    from sandbox_runner import executor, probes

    return executor, probes


def sandbox_url() -> str:
    return os.getenv("SANDBOX_URL", "").strip().rstrip("/")


def is_configured() -> bool:
    return bool(sandbox_url()) or _SANDBOX_ROOT.is_dir()


def _headers() -> dict[str, str]:
    token = os.getenv("SANDBOX_AUTH_TOKEN", "").strip()
    return {"X-Sandbox-Token": token} if token else {}


def check_health() -> dict[str, Any]:
    url = sandbox_url()
    if not url:
        ok = _SANDBOX_ROOT.is_dir()
        return {"configured": ok, "available": ok, "mode": "local" if ok else "unavailable"}
    try:
        with httpx.Client(timeout=4.0) as client:
            resp = client.get(f"{url}/health", headers=_headers())
            resp.raise_for_status()
            data = resp.json()
        config.set_setting("runtime.sandbox_health", json.dumps({"ok": True, "at": utcnow().isoformat()}))
        return {"configured": True, "available": bool(data.get("ok", True)), "mode": "remote"}
    except Exception as exc:
        config.set_setting("runtime.sandbox_health", json.dumps({"ok": False, "detail": str(exc)[:300], "at": utcnow().isoformat()}))
        return {"configured": True, "available": False, "mode": "remote", "detail": str(exc)}


def _post(path: str, payload: dict[str, Any], *, timeout: float) -> dict[str, Any]:
    from .preparation import bounded_timeout
    timeout = bounded_timeout(timeout)
    job_repo.before_external_call()
    with httpx.Client(timeout=httpx.Timeout(timeout)) as client:
        resp = client.post(f"{sandbox_url()}{path}", json=payload, headers=_headers())
    if resp.status_code >= 400:
        try:
            detail = resp.json().get("detail") or resp.text
        except ValueError:
            detail = resp.text
        raise ValueError(f"沙箱调用失败（HTTP {resp.status_code}）：{str(detail)[:500]}")
    return resp.json()


def validate_script(script_code: str) -> None:
    executor, _ = _runner()
    executor.validate_script_source(script_code)


def probe_http(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: str | None = None,
    cookies: str = "",
    verify_tls: bool = False,
    extraction: dict[str, str] | None = None,
) -> dict[str, Any]:
    from .preparation import bounded_timeout
    timeout = bounded_timeout(30)
    job_repo.before_external_call()
    if sandbox_url():
        return _post(
            "/probe/http",
            {"url": url, "method": method, "headers": headers or {}, "body": body, "cookies": cookies, "verify_tls": verify_tls, "timeout": timeout, "extraction": extraction or {}},
            timeout=timeout,
        )
    _, probes = _runner()
    return probes.probe_http(url, method=method, headers=headers, body=body, cookies=cookies, verify_tls=verify_tls, timeout=timeout, extraction=extraction)


def probe_browser(
    url: str,
    *,
    wait_ms: int = 2000,
    scroll_steps: int = 1,
    click_selector: str = "",
    actions: list[dict[str, Any]] | None = None,
    extraction: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    cookies: str = "",
    timeout_ms: int = 35_000,
) -> dict[str, Any]:
    from .preparation import bounded_timeout
    timeout_ms = int(bounded_timeout(timeout_ms / 1000) * 1000)
    job_repo.before_external_call()
    if sandbox_url():
        return _post(
            "/probe/browser",
            {
                "url": url,
                "wait_ms": wait_ms,
                "scroll_steps": scroll_steps,
                "click_selector": click_selector,
                "actions": actions or [],
                "extraction": extraction or {},
                "headers": headers or {},
                "cookies": cookies,
                "timeout_ms": timeout_ms,
            },
            timeout=max(60.0, timeout_ms / 1000 + 25.0),
        )
    _, probes = _runner()
    return probes.probe_browser(
        url,
        wait_ms=wait_ms,
        scroll_steps=scroll_steps,
        click_selector=click_selector,
        actions=actions,
        extraction=extraction,
        extra_headers=headers,
        cookies=cookies,
        timeout_ms=timeout_ms,
    )


def run_script(
    script_code: str,
    *,
    entry_url: str,
    scope_key: str = "default",
    cursor: str = "",
    max_pages: int = 2,
    max_items: int = 20,
    max_events: int = 5000,
    hard_item_limit: int = 0,
    mode: str = "trial",
    action: str = "collect",
    max_image_bytes: int = 20 * 1024 * 1024,
    headers: dict[str, str] | None = None,
    cookies: str = "",
    completed_urls: list[str] | None = None,
    timeout_seconds: int = 90,
    verify_trial_samples: bool = False,
) -> dict[str, Any]:
    from .preparation import bounded_timeout
    timeout_seconds = max(1, int(bounded_timeout(timeout_seconds)))
    job_repo.before_external_call()
    payload = {
        "script_code": script_code,
        "entry_url": entry_url,
        "scope_key": scope_key,
        "cursor": cursor,
        "max_pages": max_pages,
        "max_items": max_items,
        "max_events": max_events,
        "hard_item_limit": hard_item_limit,
        "mode": mode,
        "action": action,
        "max_image_bytes": max_image_bytes,
        "headers": headers or {},
        "cookies": cookies,
        "completed_urls": list(completed_urls or []),
        "timeout_seconds": timeout_seconds,
        "verify_trial_samples": verify_trial_samples,
    }
    if sandbox_url():
        endpoint = "/script/dry-run" if mode == "trial" else "/script/collect-slice"
        return _post(endpoint, payload, timeout=timeout_seconds + (110.0 if verify_trial_samples else 30.0))
    executor, _ = _runner()
    return executor.run_collection_script(**payload)


def fetch_media(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    cookies: str = "",
    max_bytes: int = 20 * 1024 * 1024,
    verify_tls: bool = True,
) -> tuple[bytes, str, str]:
    from .preparation import bounded_timeout
    timeout = bounded_timeout(45)
    job_repo.before_external_call()
    if sandbox_url():
        data = _post(
            "/media/fetch",
            {"url": url, "headers": headers or {}, "cookies": cookies, "max_bytes": max_bytes, "verify_tls": verify_tls, "timeout": timeout},
            timeout=timeout,
        )
        return base64.b64decode(data["content_b64"]), data["content_type"], data["final_url"]
    job_repo.before_external_call()
    _, probes = _runner()
    return probes.fetch_media(url, headers=headers, cookies=cookies, max_bytes=max_bytes, verify_tls=verify_tls, timeout=timeout)


ELEMENT_METHODS = {"element_screenshot", "inline_svg", "browser_download"}


def prepare_media(item, blob, mime, *, limit, dims=None, headers=None, cookies="", strict=True):
    """Normalize fetched media, preserving originals only from trusted renderer inputs."""
    from sandbox_runner.capture import validate_pixels
    method = item.get("capture_method")
    target = None
    svg = None
    if method in ELEMENT_METHODS:
        target = {k: item.get(k) for k in ("capture_method", "selector", "page_url")}
        target["index"] = item.get("index", 0)
        if not target["selector"] or not str(target["page_url"]).startswith(("https://", "http://")):
            raise ValueError("元素采集缺少来源页或 CSS 定位")
    elif mime == "image/svg+xml":
        svg = blob
    elif mime in {"image/png", "image/jpeg"}:
        if item.get("artifact_b64"):
            if strict:
                raise ValueError("请提供可独立核查的图片链接或元素定位")
            validate_pixels(blob, limit)
            return blob, {"capture_method": "legacy_file"}, None
        if strict:
            validate_pixels(blob, limit)
        return blob, {"capture_method": "download", "original_mime_type": mime}, None
    else:
        raise ValueError(f"不支持的图片类型：{mime}")
    long, short = dims or (2048, 0)
    args = dict(target=target, headers=headers or {}, cookies=cookies,
                limit=limit, long_edge=long, short_edge=short)
    if not sandbox_url():
        from sandbox_runner.capture import render
        return render(svg=svg, **args)
    data = _post("/media/render", {**args, "svg_b64": base64.b64encode(svg or b"").decode()}, timeout=45)
    return base64.b64decode(data["content_b64"]), data["capture"], svg or base64.b64decode(data["original"]) or None
