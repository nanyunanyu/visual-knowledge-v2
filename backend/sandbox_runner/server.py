"""FastAPI server running inside the isolated script-sandbox container."""
from __future__ import annotations

import asyncio
import base64
import os

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from . import executor, probes

app = FastAPI(title="Visual Knowledge V2 Sandbox")

MAX_CONCURRENCY = max(1, int(os.getenv("SANDBOX_MAX_CONCURRENCY", "4")))
_SEMAPHORE = asyncio.Semaphore(MAX_CONCURRENCY)


def _proxy_url() -> str | None:
    value = (os.getenv("HTTPS_PROXY") or os.getenv("HTTP_PROXY") or "").strip()
    return value or None


def _require_token(token: str | None) -> None:
    expected = (os.getenv("SANDBOX_AUTH_TOKEN") or "").strip()
    if expected and token != expected:
        raise HTTPException(status_code=401, detail="Unauthorized sandbox call")


class HttpProbeRequest(BaseModel):
    url: str
    method: str = "GET"
    headers: dict[str, str] = Field(default_factory=dict)
    body: str | None = None
    cookies: str = ""
    verify_tls: bool = False
    timeout: float = Field(default=30, gt=0, le=45)
    extraction: dict[str, str] = Field(default_factory=dict)


class BrowserProbeRequest(BaseModel):
    url: str
    wait_ms: int = 2000
    scroll_steps: int = 1
    click_selector: str = ""
    actions: list[dict] = Field(default_factory=list, max_length=5)
    extraction: dict[str, str] = Field(default_factory=dict)
    headers: dict[str, str] = Field(default_factory=dict)
    cookies: str = ""
    timeout_ms: int = 35_000


class RunScriptRequest(BaseModel):
    script_code: str
    entry_url: str
    scope_key: str = "default"
    cursor: str = ""
    max_pages: int = 2
    max_items: int = 20
    max_events: int = 5000
    hard_item_limit: int = 0
    mode: str = "trial"
    action: str = "collect"
    max_image_bytes: int = 20 * 1024 * 1024
    headers: dict[str, str] = Field(default_factory=dict)
    cookies: str = ""
    completed_urls: list[str] = Field(default_factory=list)
    timeout_seconds: int = 90
    verify_trial_samples: bool = False


class FetchMediaRequest(BaseModel):
    url: str
    headers: dict[str, str] = Field(default_factory=dict)
    cookies: str = ""
    max_bytes: int = 20 * 1024 * 1024
    verify_tls: bool = True
    timeout: float = Field(default=45, gt=0, le=60)


@app.get("/health")
def health():
    return {"ok": True, "max_concurrency": MAX_CONCURRENCY}


@app.post("/probe/http")
async def probe_http(payload: HttpProbeRequest, x_sandbox_token: str | None = Header(default=None)):
    _require_token(x_sandbox_token)
    async with _SEMAPHORE:
        try:
            return await asyncio.to_thread(
                probes.probe_http,
                payload.url,
                method=payload.method,
                timeout=payload.timeout,
                extraction=payload.extraction,
                headers=payload.headers,
                body=payload.body,
                cookies=payload.cookies,
                verify_tls=payload.verify_tls,
                proxy_url=_proxy_url(),
            )
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"HTTP probe failed: {exc}") from exc


@app.post("/probe/browser")
async def probe_browser(payload: BrowserProbeRequest, x_sandbox_token: str | None = Header(default=None)):
    _require_token(x_sandbox_token)
    async with _SEMAPHORE:
        try:
            return await asyncio.to_thread(
                probes.probe_browser,
                payload.url,
                wait_ms=payload.wait_ms,
                scroll_steps=payload.scroll_steps,
                click_selector=payload.click_selector,
                actions=payload.actions,
                extraction=payload.extraction,
                extra_headers=payload.headers,
                cookies=payload.cookies,
                timeout_ms=payload.timeout_ms,
                proxy_url=_proxy_url(),
            )
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Browser probe failed: {exc}") from exc


async def _run_script_impl(payload: RunScriptRequest, x_sandbox_token: str | None):
    _require_token(x_sandbox_token)
    async with _SEMAPHORE:
        try:
            return await asyncio.to_thread(
                executor.run_collection_script,
                payload.script_code,
                entry_url=payload.entry_url,
                scope_key=payload.scope_key,
                cursor=payload.cursor,
                max_pages=payload.max_pages,
                max_items=payload.max_items,
                max_events=payload.max_events,
                hard_item_limit=payload.hard_item_limit,
                mode=payload.mode,
                action=payload.action,
                max_image_bytes=payload.max_image_bytes,
                headers=payload.headers,
                cookies=payload.cookies,
                completed_urls=payload.completed_urls,
                timeout_seconds=payload.timeout_seconds,
                proxy_url=_proxy_url(),
                verify_trial_samples=payload.verify_trial_samples,
            )
        except executor.ScriptValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Sandbox execution failed: {exc}") from exc


@app.post("/script/dry-run")
async def dry_run(payload: RunScriptRequest, x_sandbox_token: str | None = Header(default=None)):
    return await _run_script_impl(payload, x_sandbox_token)


@app.post("/script/collect-slice")
async def collect_slice(payload: RunScriptRequest, x_sandbox_token: str | None = Header(default=None)):
    return await _run_script_impl(payload, x_sandbox_token)


@app.post("/media/fetch")
async def fetch_media(payload: FetchMediaRequest, x_sandbox_token: str | None = Header(default=None)):
    _require_token(x_sandbox_token)
    async with _SEMAPHORE:
        try:
            blob, mime, final_url = await asyncio.to_thread(
                probes.fetch_media,
                payload.url,
                headers=payload.headers,
                cookies=payload.cookies,
                max_bytes=payload.max_bytes,
                timeout=payload.timeout,
                verify_tls=payload.verify_tls,
                proxy_url=_proxy_url(),
            )
            return {
                "final_url": final_url,
                "content_type": mime,
                "bytes": len(blob),
                "content_b64": base64.b64encode(blob).decode("ascii"),
            }
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Media fetch failed: {exc}") from exc


class CaptureRequest(BaseModel):
    svg_b64: str = ""
    target: dict | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    cookies: str = ""
    limit: int
    long_edge: int = 2048
    short_edge: int = 0


@app.post("/media/render")
async def render_media(payload: CaptureRequest, x_sandbox_token: str | None = Header(default=None)):
    from .capture import render
    _require_token(x_sandbox_token)
    async with _SEMAPHORE:
        try:
            args = payload.model_dump()
            raw = args.pop("svg_b64")
            png, meta, original = await asyncio.wait_for(asyncio.to_thread(
                render, **args, svg=base64.b64decode(raw) if raw else None, proxy_url=_proxy_url()
            ), timeout=42)
            return {"content_b64": base64.b64encode(png).decode(), "capture": meta,
                    "original": base64.b64encode(original).decode() if original and not raw else ""}
        except Exception as exc:
            raise HTTPException(status_code=422, detail=f"图片渲染失败：{exc}") from exc
