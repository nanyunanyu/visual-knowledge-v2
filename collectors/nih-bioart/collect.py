"""NIH NIAID BioArt Source collector conforming to the V2 collect(ctx) contract."""
from __future__ import annotations

import html as html_lib
import json
import re
import time
import urllib.request
from urllib.error import HTTPError

BASE = "https://bioart.niaid.nih.gov"
UA = "VisualKnowledgeV2/0.2 (research; NIH BioArt)"
H4_RE = re.compile(r'<h4 class="MuiTypography-root MuiTypography-h4[^"]*">([^<]+)</h4>')
FILEMAP_RE = re.compile(r'\\"filemapping\\":(\{(?:\\.|[^\\])*?\})(?=\}\],\[)')
PNG_ID_RE = re.compile(r'"PNG"\s*:\s*(\d+)')
ENTRY_ID_RE = re.compile(r"/bioart/(\d+)")


def _get(url: str, timeout: int = 30) -> tuple[int, str]:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except HTTPError as exc:
        return exc.code, ""


def collect(ctx: dict):
    cursor = str(ctx.get("cursor") or "").strip()
    start_id = int(cursor) if cursor.isdigit() else 1
    max_pages = int(ctx.get("max_pages") or 2)
    per_slice = max(1, max_pages) * 15
    emitted = 0
    current = start_id
    consecutive_miss = 0

    # First discover real max ID range from discover page when starting at 1
    while emitted < per_slice and consecutive_miss < 40:
        url = f"{BASE}/bioart/{current}"
        status, body = _get(url)
        if status == 404 or not body:
            consecutive_miss += 1
            current += 1
            time.sleep(0.2)
            continue
        consecutive_miss = 0
        title_m = H4_RE.search(body)
        title = html_lib.unescape(title_m.group(1)).strip() if title_m else f"BioArt #{current}"
        png_ids: list[int] = []
        fm = FILEMAP_RE.search(body)
        if fm:
            raw_json = fm.group(1).replace('\\"', '"').replace("\\\\", "\\")
            png_ids = [int(x) for x in PNG_ID_RE.findall(raw_json)]
        if not png_ids:
            png_ids = [int(x) for x in re.findall(rf"/api/bioarts/{current}/files/(\d+)", body)]
        if png_ids:
            yield {"event": "page", "url": url, "cursor": str(current)}
            yield {
                "event": "item",
                "image_url": f"{BASE}/api/bioarts/{current}/files/{png_ids[0]}",
                "page_url": url,
                "stable_id": f"bioart:{current}:{png_ids[0]}",
                "title": title,
                "license": "Public Domain / CC-BY",
            }
            emitted += 1
        current += 1
        time.sleep(0.25)

    exhausted = consecutive_miss >= 40
    yield {"event": "done", "next_cursor": "" if exhausted else str(current), "exhausted": exhausted}
