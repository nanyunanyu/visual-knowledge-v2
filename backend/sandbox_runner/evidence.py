"""Evaluate bounded extraction rules on actual source bytes; never trust AI conclusions."""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup


def field(value: Any, path: str) -> tuple[bool, Any]:
    if not path:
        return True, value
    for part in path.split(".")[:12]:
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        else:
            return False, None
    return True, value


def extract(
    text: str,
    url: str,
    rules: dict[str, str],
    *,
    truncated: bool = False,
    rendered: bool = False,
) -> dict[str, Any]:
    if not rules:
        return {}
    try:
        if rules.get("kind") == "json" or (
            "items_path" in rules and "kind" not in rules
        ):
            data = json.loads(text)
            found, rows = field(data, rules["items_path"])
            next_found, nxt = (
                field(data, rules.get("next_path", ""))
                if rules.get("next_path")
                else (False, None)
            )
            _, total = (
                field(data, rules.get("total_path", ""))
                if rules.get("total_path")
                else (False, None)
            )
            if not found or not isinstance(rows, list):
                return {"error": "items_path 未定位到数组"}
            items = []
            for row in rows[:1000]:
                _, image = field(row, rules.get("image_path", "image_url"))
                _, detail = field(row, rules.get("detail_path", "page_url"))
                _, desc = field(row, rules.get("description_path", "description"))
                items.append(
                    {
                        "image_url": urljoin(url, image)
                        if isinstance(image, str)
                        else "",
                        "page_url": urljoin(url, detail)
                        if isinstance(detail, str)
                        else "",
                        "description": desc[:1000] if isinstance(desc, str) else "",
                    }
                )
            return {
                "kind": "json",
                "count": len(rows),
                "items": items,
                "next_observed": next_found,
                "next_value": nxt
                if isinstance(nxt, (str, int, bool, type(None)))
                else "[complex]",
                "terminal": next_found and nxt in (None, False, "", 0),
                "total": total if isinstance(total, int) else None,
                "truncated": truncated or len(rows) > 1000,
            }
        soup = BeautifulSoup(text, "html.parser")
        rows = soup.select(rules.get("items_css") or "img")
        next_nodes = soup.select(rules["next_css"]) if rules.get("next_css") else []
        links = [
            urljoin(url, str(n.get("href") or n.get("data-url") or ""))
            for n in next_nodes
            if not n.has_attr("disabled") and n.get("aria-disabled") != "true"
        ]
        # A static finite page requires no scripts or form/button-driven loading.
        dynamic = bool(
            soup.select(
                "script[src], script:not([type]), button, form, [data-next], [data-cursor]"
            )
        )
        navigation = [
            a
            for a in soup.select("a[href]")
            if not a.has_attr("disabled")
            and a.get("aria-disabled") != "true"
            and (
                re.search(
                    r"[?&](?:page|p|offset|cursor)=|/page/", a.get("href", ""), re.I
                )
                or a.get("rel") == ["next"]
                or re.search(
                    r"\bnext\b|下一页|加载更多", a.get_text(" ", strip=True), re.I
                )
            )
        ]
        items = []
        for row in rows[:1000]:
            image = (
                row.select_one(rules["image_css"])
                if rules.get("image_css")
                else (row if row.name == "img" else row.select_one("img"))
            )
            figure = row.find_parent("figure") if row.name == "img" else row
            desc = (
                row.select_one(rules["description_css"])
                if rules.get("description_css")
                else (figure.find("figcaption") if figure else None)
            )
            detail = (
                row.select_one(rules["detail_css"]) if rules.get("detail_css") else None
            )
            image_url = (
                str(
                    image.get("data-original")
                    or image.get("data-src")
                    or image.get("src")
                    or ""
                )
                if image
                else ""
            )
            items.append(
                {
                    "image_url": urljoin(url, image_url) if image_url else "",
                    "page_url": urljoin(url, str(detail.get("href") or ""))
                    if detail
                    else url,
                    "description": desc.get_text(" ", strip=True)[:1000]
                    if desc
                    else "",
                }
            )
        explicit_end = (
            bool(soup.select(rules["terminal_css"]))
            if rules.get("terminal_css")
            else bool(
                next_nodes
                and all(
                    n.has_attr("disabled") or n.get("aria-disabled") == "true"
                    for n in next_nodes
                )
            )
        )
        terminal = (
            bool(rules.get("next_css"))
            and not links
            and not navigation
            and (explicit_end or (not dynamic and not rendered))
        )
        return {
            "kind": "html",
            "count": len(rows),
            "items": items,
            "next_observed": bool(rules.get("next_css")),
            "next_urls": links[:20],
            "terminal": terminal,
            "dynamic": dynamic,
            "truncated": truncated or len(rows) > 1000,
        }
    except Exception as exc:
        return {"error": str(exc)[:200]}
