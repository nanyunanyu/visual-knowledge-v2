"""Wikimedia Commons Category collector conforming to the V2 collect(ctx) contract."""
from __future__ import annotations

import html
import json
import re
import time
import urllib.parse
import urllib.request

API = "https://commons.wikimedia.org/w/api.php"
UA = "VisualKnowledgeV2/0.2 (educational visual-knowledge dataset)"


def _plain(val: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", val or ""))).strip()


def _category_title(entry_url: str) -> str:
    path = urllib.parse.unquote(urllib.parse.urlsplit(entry_url).path)
    title = path.split("/wiki/", 1)[1].replace("_", " ") if "/wiki/" in path else "Category:Human_anatomy"
    return title


def collect(ctx: dict):
    entry_url = ctx["entry_url"]
    category = _category_title(entry_url)
    cmcontinue = str(ctx.get("cursor") or "")
    max_pages = max(1, int(ctx.get("max_pages") or 2))

    for _ in range(max_pages):
        params = {
            "action": "query",
            "format": "json",
            "generator": "categorymembers",
            "gcmtitle": category,
            "gcmtype": "file",
            "gcmlimit": "40",
            "prop": "imageinfo",
            "iiprop": "url|mime|size|extmetadata",
            "iiurlwidth": "2048",
        }
        if cmcontinue:
            params["gcmcontinue"] = cmcontinue
        req = urllib.request.Request(f"{API}?{urllib.parse.urlencode(params)}", headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.loads(resp.read().decode("utf-8"))

        page_url = f"{entry_url.split('?', 1)[0]}?cmcontinue={urllib.parse.quote(cmcontinue)}" if cmcontinue else entry_url
        yield {"event": "page", "url": page_url, "cursor": cmcontinue}

        pages = (payload.get("query") or {}).get("pages") or {}
        for page_id, page in pages.items():
            infos = page.get("imageinfo") or []
            if not infos:
                continue
            info = infos[0]
            mime = info.get("mime") or ""
            if mime not in {"image/jpeg", "image/png"}:
                continue
            img_url = info.get("url") or info.get("thumburl") or ""
            if not img_url:
                continue
            meta = info.get("extmetadata") or {}
            yield {
                "event": "item",
                "image_url": img_url,
                "page_url": f"https://commons.wikimedia.org/?curid={page_id}",
                "stable_id": f"commons:{page_id}",
                "title": str(page.get("title") or "").removeprefix("File:"),
                "description": _plain((meta.get("ImageDescription") or {}).get("value") or "")[:1000],
                "license": _plain((meta.get("LicenseShortName") or {}).get("value") or "")[:200],
                "attribution": _plain((meta.get("Artist") or {}).get("value") or "")[:300],
            }

        cmcontinue = str(((payload.get("continue") or {}).get("gcmcontinue")) or "")
        if not cmcontinue:
            yield {"event": "done", "next_cursor": "", "exhausted": True}
            return
        time.sleep(0.35)

    yield {"event": "done", "next_cursor": cmcontinue, "exhausted": False}
