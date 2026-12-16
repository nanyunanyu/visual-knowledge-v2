"""HTTP, headless Playwright DOM/XHR, and media fetching inside the isolated sandbox."""
from __future__ import annotations

import hashlib
import io
import json
import re
import time
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from PIL import Image

from .image_context import attach_image_descriptions
from .evidence import extract

BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
HTML_TYPES = {"text/html", "application/xhtml+xml"}
JSON_TYPES = {"application/json", "application/ld+json", "text/json", "application/problem+json"}
IMAGE_TYPES = {"image/jpeg", "image/png"}
MAX_TEXT_PREVIEW = 12_000
MAX_XHR_PREVIEW = 2_500
MAX_XHR_ITEMS = 30
_TOTAL_KEYS = {"total", "total_count", "totalcount", "totalitems", "total_items", "totalresults", "total_results", "count", "numfound", "records"}


class _HtmlDigestParser(HTMLParser):
    def __init__(self, base_url: str):
        super().__init__()
        self.base_url = base_url
        self.title = ""
        self.canonical = ""
        self.license_url = ""
        self._in_title = False
        self._anchors: list[str] = []
        self._anchor_text: list[str] = []
        self.links: list[dict[str, str]] = []
        self.images: list[dict[str, str]] = []
        self.meta_images: list[str] = []
        self.scripts: list[str] = []
        self._in_script = False
        self._script_buf: list[str] = []
        self._script_hint = ""

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "title":
            self._in_title = True
        elif tag == "link" and values.get("href"):
            rels = (values.get("rel") or "").lower().split()
            href = urljoin(self.base_url, values["href"])
            if "canonical" in rels and not self.canonical:
                self.canonical = href
            if "license" in rels and not self.license_url:
                self.license_url = href
        elif tag == "a" and values.get("href"):
            href = values["href"]
            rels = (values.get("rel") or "").lower().split()
            if "license" in rels and not self.license_url:
                self.license_url = urljoin(self.base_url, href)
            self._anchors.append(href)
            self._anchor_text.append("")
        elif tag == "img":
            src = values.get("src") or values.get("data-src") or values.get("data-original") or ""
            if src or values.get("srcset"):
                self.images.append(
                    {
                        "src": urljoin(self.base_url, src) if src else "",
                        "srcset": (values.get("srcset") or "")[:300],
                        "alt": (values.get("alt") or "")[:120],
                        "parent_href": urljoin(self.base_url, self._anchors[-1]) if self._anchors else "",
                    }
                )
        elif tag == "meta":
            label = (values.get("property") or values.get("name") or "").lower()
            if label in {"og:image", "og:image:url", "twitter:image", "twitter:image:src"} and values.get("content"):
                self.meta_images.append(urljoin(self.base_url, values["content"]))
        elif tag == "script":
            self._in_script = True
            self._script_buf = []
            self._script_hint = f"id={values.get('id', '')} type={values.get('type', '')}".strip()

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if self._anchor_text:
            self._anchor_text[-1] += data
        if self._in_script and len("".join(self._script_buf)) < 4000:
            self._script_buf.append(data)

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        elif tag == "a" and self._anchors:
            href = urljoin(self.base_url, self._anchors.pop())
            text = re.sub(r"\s+", " ", self._anchor_text.pop()).strip()[:80]
            if urlparse(href).scheme in {"http", "https"}:
                if not self.license_url and ("license" in text.lower() or "creativecommons.org" in href.lower()):
                    self.license_url = href
                self.links.append({"url": href, "text": text})
        elif tag == "script" and self._in_script:
            self._in_script = False
            snippet = "".join(self._script_buf).strip()
            if snippet and ("__NEXT_DATA__" in self._script_hint or "json" in self._script_hint.lower() or "filemapping" in snippet or len(snippet) > 120):
                self.scripts.append(f"[{self._script_hint}] {snippet[:1500]}")


def _json_shape(obj: Any, depth: int = 0) -> Any:
    if depth >= 4:
        return type(obj).__name__
    if isinstance(obj, dict):
        return {str(k)[:80]: _json_shape(v, depth + 1) for k, v in list(obj.items())[:20]}
    if isinstance(obj, list):
        return [_json_shape(obj[0], depth + 1)] if obj else []
    return type(obj).__name__


def _extract_json_totals(obj: Any, depth: int = 0) -> list[dict[str, Any]]:
    hints: list[dict[str, Any]] = []
    if depth > 4:
        return hints
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k.lower() in _TOTAL_KEYS and isinstance(v, int) and v >= 0:
                hints.append({"field": k, "value": v})
            elif isinstance(v, (dict, list)):
                hints.extend(_extract_json_totals(v, depth + 1))
    elif isinstance(obj, list) and obj:
        hints.extend(_extract_json_totals(obj[0], depth + 1))
    return hints[:10]


def _client_headers(extra_headers: dict[str, str] | None = None, cookies: str = "") -> dict[str, str]:
    headers = {
        "User-Agent": BROWSER_USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/json,application/xml;q=0.9,image/*;q=0.8,*/*;q=0.5",
    }
    for key, value in (extra_headers or {}).items():
        if isinstance(key, str) and isinstance(value, str) and key.lower() not in {"host", "content-length"}:
            headers[key] = value
    if cookies:
        headers["Cookie"] = cookies
    return headers


def _mime_from_header(content_type: str) -> str:
    return (content_type or "").split(";", 1)[0].strip().lower()


def _detect_image_mime(blob: bytes, header_mime: str) -> str:
    if header_mime == "image/svg+xml" or (header_mime in {"", "text/plain", "application/octet-stream", "application/xml"} and b"<svg" in blob[:512]):
        return "image/svg+xml"
    if header_mime in IMAGE_TYPES:
        return header_mime
    if blob.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if blob.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    return header_mime


def inspect_image_bytes(blob: bytes) -> dict[str, Any]:
    digest = hashlib.sha256(blob).hexdigest()
    try:
        with Image.open(io.BytesIO(blob)) as img:
            fmt = (img.format or "").upper()
            width, height = img.size
            img.verify()
        if fmt not in {"JPEG", "PNG"}:
            return {"valid": False, "sha256": digest, "bytes": len(blob), "error": f"Unsupported format: {fmt}"}
        return {"valid": True, "sha256": digest, "bytes": len(blob), "format": fmt, "width": width, "height": height}
    except Exception as exc:
        return {"valid": False, "sha256": digest, "bytes": len(blob), "error": str(exc)}


def _strip_html_noise(text: str) -> str:
    cleaned = re.sub(r"<(script|style|noscript|svg)\b[^>]*>.*?</\1>", " ", text, flags=re.I | re.S)
    cleaned = re.sub(r"<!--.*?-->", " ", cleaned, flags=re.S)
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned.strip()[:MAX_TEXT_PREVIEW]


def probe_http(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: str | None = None,
    cookies: str = "",
    timeout: float = 30.0,
    max_bytes: int = 2_000_000,
    extraction: dict[str, str] | None = None,
    verify_tls: bool = False,
    proxy_url: str | None = None,
) -> dict[str, Any]:
    req_headers = _client_headers(headers, cookies)
    client_kwargs: dict[str, Any] = {
        "follow_redirects": True,
        "max_redirects": 5,
        "timeout": timeout,
        "verify": verify_tls,
    }
    if proxy_url:
        client_kwargs["proxy"] = proxy_url

    with httpx.Client(**client_kwargs) as client:
        with client.stream(method.upper(), url, headers=req_headers, content=body.encode("utf-8") if body else None) as resp:
            chunks: list[bytes] = []
            total = 0
            for chunk in resp.iter_bytes():
                chunks.append(chunk)
                total += len(chunk)
                if total >= max_bytes:
                    break
            raw = b"".join(chunks)[:max_bytes]
            final_url = str(resp.url)
            status = resp.status_code
            raw_ct = resp.headers.get("content-type", "")
            mime = _detect_image_mime(raw, _mime_from_header(raw_ct))
            resp_headers = {
                k.lower(): v
                for k, v in resp.headers.items()
                if k.lower() in {"content-type", "content-length", "content-disposition", "link", "location", "server"}
            }

    result: dict[str, Any] = {
        "url": url,
        "final_url": final_url,
        "status": status,
        "content_type": mime,
        "bytes": len(raw),
        "headers": resp_headers,
    }
    if mime == "image/svg+xml" and status == 200:
        from .capture import svg_size
        try:
            width, height = svg_size(raw)
            result["image_info"] = dict(valid=True, width=width, height=height, format="SVG")
        except Exception as exc:
            result["image_info"] = dict(valid=False, error=str(exc)[:200])
        return result
    if mime in IMAGE_TYPES:
        result["image_info"] = inspect_image_bytes(raw)
        return result

    text = raw.decode("utf-8", errors="replace")
    result["extracted"] = extract(text, final_url, extraction or {}, truncated=total >= max_bytes)
    if mime in JSON_TYPES or text.lstrip().startswith(("{", "[")):
        try:
            parsed = json.loads(text)
            result["json_shape"] = _json_shape(parsed)
            result["total_hints"] = _extract_json_totals(parsed)
            result["json_preview"] = json.dumps(parsed, ensure_ascii=False, indent=2)[:MAX_TEXT_PREVIEW]
            return result
        except ValueError:
            pass

    if mime in HTML_TYPES or "<html" in text[:1000].lower():
        parser = _HtmlDigestParser(final_url)
        try:
            parser.feed(text)
            parser.close()
        except Exception:
            pass
        result["title"] = re.sub(r"\s+", " ", parser.title).strip()[:200]
        result["canonical_url"] = parser.canonical
        result["license_url"] = parser.license_url
        head_links = parser.links[:80]
        head_urls = {item["url"] for item in head_links}
        pager_links = [
            item
            for item in parser.links[80:]
            if item["url"] not in head_urls
            and (
                re.search(r"[?&](?:page|p|offset|cursor)=", item["url"], re.I)
                or re.search(r"\b(?:next|older|more|page)\b|下一页|下页", item.get("text", ""), re.I)
            )
        ][:20]
        result["links"] = head_links + pager_links
        result["images"] = attach_image_descriptions(text, final_url, parser.images[:40])
        result["meta_images"] = parser.meta_images[:10]
        result["embedded_scripts"] = parser.scripts[:8]
        result["html_digest"] = _strip_html_noise(text)
        return result

    result["text_preview"] = text[:MAX_TEXT_PREVIEW]
    return result


_BROWSER_DIGEST_JS = r"""() => {
  const title = document.title || "";
  const images = [];
  for (const img of document.querySelectorAll("img")) {
    const rect = img.getBoundingClientRect();
    const anchor = img.closest("a[href]");
    const figure = img.closest("figure");
    const caption = figure && figure.querySelectorAll("img").length === 1
      ? Array.from(figure.querySelectorAll("figcaption")).find(el => el.closest("figure") === figure) : null;
    const described = (img.getAttribute("aria-describedby") || "").split(/\s+/).map(id => id ? document.getElementById(id) : null).filter(Boolean);
    const item = img.closest("article, li, figure");
    const rawItemText = item && item.querySelectorAll("img").length === 1 ? (item.innerText || "").replace(/\s+/g, " ").trim() : "";
    const itemText = rawItemText.length <= 1200 ? rawItemText : "";
    const captionText = caption ? (caption.innerText || "").replace(/\s+/g, " ").trim().slice(0, 2000) : "";
    const describedText = described.map(el => (el.innerText || "").replace(/\s+/g, " ").trim()).join(" ").slice(0, 2000);
    const description = captionText || describedText || itemText || (img.getAttribute("alt") || "").slice(0, 500);
    const sourceKind = captionText ? "figcaption" : describedText ? "aria_describedby" : itemText ? "item_text" : (img.getAttribute("alt") ? "alt" : "");
    const matchMethod = captionText ? "same_figure" : describedText ? "describedby_id" : itemText ? "same_item" : (description ? "same_image" : "");
    images.push({
      src: img.currentSrc || img.getAttribute("src") || img.getAttribute("data-src") || "",
      srcset: (img.getAttribute("srcset") || "").slice(0, 240),
      alt: (img.getAttribute("alt") || "").slice(0, 120),
      description,
      description_meta: description ? { source_kind: sourceKind, source_url: location.href, match_method: matchMethod, confidence: ["figcaption", "aria_describedby"].includes(sourceKind) ? "high" : itemText ? "medium" : "low" } : {},
      naturalWidth: img.naturalWidth || 0,
      naturalHeight: img.naturalHeight || 0,
      visible: rect.width > 0 && rect.height > 0,
      parentHref: anchor ? anchor.href : ""
    });
    if (images.length >= 50) break;
  }
  const links = [];
  const seen = new Set();
  for (const a of document.querySelectorAll("a[href]")) {
    if (seen.has(a.href)) continue;
    seen.add(a.href);
    links.push({
      url: a.href,
      text: (a.innerText || a.getAttribute("aria-label") || "").replace(/\s+/g, " ").trim().slice(0, 80),
      rel: a.getAttribute("rel") || ""
    });
    if (links.length >= 120) break;
  }
  const controls = [];
  for (const el of document.querySelectorAll("button, a[rel='next'], [class*='pag'], [class*='next'], [class*='more']")) {
    const label = (el.innerText || el.getAttribute("aria-label") || "").replace(/\s+/g, " ").trim().slice(0, 60);
    if (!label && !el.getAttribute("href")) continue;
    controls.push({
      tag: el.tagName.toLowerCase(),
      className: (el.className && typeof el.className === "string") ? el.className.slice(0, 80) : "",
      text: label,
      href: el.getAttribute("href") || ""
    });
    if (controls.length >= 25) break;
  }
  const embeddedScripts = [];
  for (const sc of document.querySelectorAll("script")) {
    const id = sc.id || "";
    const type = sc.type || "";
    const txt = sc.textContent || "";
    if (id === "__NEXT_DATA__" || type.includes("json") || txt.includes("filemapping") || txt.length > 200) {
      embeddedScripts.push({ id, type, preview: txt.slice(0, 1500) });
      if (embeddedScripts.length >= 6) break;
    }
  }
  const root = document.body ? document.body.cloneNode(true) : null;
  let bodyDigest = "";
  if (root) {
    for (const bad of root.querySelectorAll("script, style, svg, noscript")) bad.remove();
    bodyDigest = root.innerHTML.replace(/\s+/g, " ").slice(0, 10000);
  }
  return { title, images, links, controls, embeddedScripts, bodyDigest };
}"""


def probe_browser(
    url: str,
    *,
    wait_ms: int = 2000,
    scroll_steps: int = 1,
    click_selector: str = "",
    actions: list[dict[str, Any]] | None = None,
    extraction: dict[str, str] | None = None,
    extra_headers: dict[str, str] | None = None,
    cookies: str = "",
    timeout_ms: int = 35_000,
    proxy_url: str | None = None,
) -> dict[str, Any]:
    from playwright.sync_api import sync_playwright

    deadline = time.monotonic() + timeout_ms / 1000

    def remaining_ms(cap):
        remaining = int((deadline - time.monotonic()) * 1000)
        if remaining <= 0:
            raise TimeoutError("Browser probe deadline exceeded")
        return min(cap, remaining)

    xhr_events: list[dict[str, Any]] = []
    launch_kwargs: dict[str, Any] = {
        "headless": True,
        "chromium_sandbox": True,
        "args": ["--disable-webrtc", "--enforce-webrtc-ip-permission-check"],
    }
    if proxy_url:
        launch_kwargs["proxy"] = {"server": proxy_url}

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(**launch_kwargs)
        try:
            context_kwargs: dict[str, Any] = {"user_agent": BROWSER_USER_AGENT, "ignore_https_errors": True}
            headers = {
                k: v
                for k, v in (extra_headers or {}).items()
                if isinstance(k, str) and isinstance(v, str) and k.lower() not in {"host", "content-length", "user-agent"}
            }
            if cookies:
                headers["Cookie"] = cookies
            if headers:
                context_kwargs["extra_http_headers"] = headers
            context = browser.new_context(**context_kwargs)
            page = context.new_page()
            page.set_default_timeout(remaining_ms(timeout_ms))

            def on_response(response):
                if len(xhr_events) >= MAX_XHR_ITEMS:
                    return
                req = response.request
                if req.resource_type not in {"xhr", "fetch", "document"}:
                    return
                ct = _mime_from_header(response.headers.get("content-type", ""))
                if req.resource_type == "document" and response.url == url:
                    return
                entry: dict[str, Any] = {
                    "url": response.url,
                    "method": req.method,
                    "resource_type": req.resource_type,
                    "status": response.status,
                    "content_type": ct,
                }
                if req.post_data:
                    entry["post_data"] = req.post_data[:600]
                if ct in JSON_TYPES or "json" in ct or "text/plain" in ct:
                    try:
                        entry["body_preview"] = response.text()[:MAX_XHR_PREVIEW]
                    except Exception:
                        pass
                xhr_events.append(entry)

            page.on("response", on_response)
            resp = page.goto(url, wait_until="domcontentloaded", timeout=remaining_ms(timeout_ms))
            page.wait_for_timeout(remaining_ms(max(300, min(wait_ms, 10_000))))
            for _ in range(max(0, min(scroll_steps, 5))):
                page.evaluate("window.scrollBy(0, window.innerHeight)")
                page.wait_for_timeout(remaining_ms(700))
            if click_selector:
                try:
                    page.locator(click_selector).first.click(timeout=remaining_ms(5000))
                    page.wait_for_timeout(remaining_ms(1200))
                except Exception as exc:
                    xhr_events.append({"click_error": f"{click_selector}: {exc}"})

            action_results = []
            for action in (actions or [])[:5]:
                kind = action.get("type")
                try:
                    if kind == "click":
                        page.locator(str(action.get("selector") or "")).first.click(timeout=remaining_ms(5000))
                    elif kind == "scroll":
                        page.evaluate("window.scrollBy(0, window.innerHeight)")
                    elif kind != "wait":
                        raise ValueError("未知浏览器操作")
                    page.wait_for_timeout(remaining_ms(min(max(int(action.get("wait_ms") or 700), 1), 2000)))
                    action_results.append({"type": kind, "ok": True})
                except Exception as exc:
                    action_results.append({"type": kind, "ok": False, "error": str(exc)[:200]})
                    break
            remaining_ms(timeout_ms)
            digest = page.evaluate(_BROWSER_DIGEST_JS)
            return {
                "url": url,
                "final_url": page.url,
                "status": resp.status if resp else 0,
                "xhr_requests": xhr_events,
                "actions": action_results,
                "extracted": extract(page.content(), page.url, extraction or {}, rendered=True),
                **digest,
            }
        finally:
            browser.close()


def fetch_media(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    cookies: str = "",
    max_bytes: int = 20 * 1024 * 1024,
    timeout: float = 45.0,
    verify_tls: bool = True,
    proxy_url: str | None = None,
) -> tuple[bytes, str, str]:
    req_headers = _client_headers(headers, cookies)
    req_headers["Accept"] = "image/jpeg,image/png,image/*;q=0.9,*/*;q=0.5"
    client_kwargs: dict[str, Any] = {
        "follow_redirects": True,
        "max_redirects": 5,
        "timeout": timeout,
        "verify": verify_tls,
    }
    if proxy_url:
        client_kwargs["proxy"] = proxy_url
    retryable_statuses = {408, 425, 429, 500, 502, 503, 504}
    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            with httpx.Client(**client_kwargs) as client:
                with client.stream("GET", url, headers=req_headers) as resp:
                    resp.raise_for_status()
                    chunks: list[bytes] = []
                    total = 0
                    for chunk in resp.iter_bytes():
                        total += len(chunk)
                        if total > max_bytes:
                            raise ValueError(f"媒体响应超过大小上限（{max_bytes:,} 字节）")
                        chunks.append(chunk)
                    blob = b"".join(chunks)
                    raw_ct = _mime_from_header(resp.headers.get("content-type", ""))
                    mime = _detect_image_mime(blob, raw_ct)
                    return blob, mime, str(resp.url)
        except httpx.HTTPStatusError as exc:
            last_exc = exc
            if attempt == 2 or exc.response.status_code not in retryable_statuses:
                raise
            time.sleep(0.5 * (attempt + 1))
        except (httpx.TransportError, httpx.TimeoutException, OSError) as exc:
            last_exc = exc
            if attempt == 2:
                raise
            time.sleep(0.5 * (attempt + 1))
    assert last_exc is not None
    raise last_exc
