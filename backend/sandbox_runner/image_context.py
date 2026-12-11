"""Extract image-specific descriptions without assigning shared page introductions."""
from __future__ import annotations

import re
from typing import Any

from bs4 import BeautifulSoup, Tag


def _node_text(node: Tag) -> str:
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip()[:2000]


def attach_image_descriptions(html: str, base_url: str, images: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Attach only local, image-specific text to parsed image records."""
    try:
        soup = BeautifulSoup(html, "html.parser")
    except Exception:
        return images
    image_nodes = [
        img for img in soup.find_all("img")
        if img.get("src") or img.get("data-src") or img.get("data-original") or img.get("srcset")
    ]
    for img, record in zip(image_nodes, images):
        description = ""
        source_kind = ""
        match_method = ""
        figure = img.find_parent("figure")
        if figure and len(figure.find_all("img")) == 1:
            caption = next(
                (node for node in figure.find_all("figcaption") if node.find_parent("figure") is figure),
                None,
            )
            if caption:
                description = _node_text(caption)
                source_kind, match_method = "figcaption", "same_figure"
        if not description and img.get("aria-describedby"):
            parts = []
            for ident in str(img.get("aria-describedby")).split():
                node = soup.find(id=ident)
                if node:
                    parts.append(node.get_text(" ", strip=True))
            if parts:
                description = re.sub(r"\s+", " ", " ".join(parts)).strip()[:2000]
                source_kind, match_method = "aria_describedby", "describedby_id"
        if not description:
            parent = img.find_parent(["article", "li", "figure"])
            if parent and len(parent.find_all("img")) == 1:
                text = parent.get_text(" ", strip=True)
                if text and len(text) <= 1200:
                    description = re.sub(r"\s+", " ", text).strip()[:2000]
                    source_kind, match_method = "item_text", "same_item"
        if description:
            record["description"] = description
            record["description_meta"] = {
                "source_kind": source_kind or "item_text",
                "source_url": base_url,
                "match_method": match_method or "same_item",
                "confidence": "high" if source_kind in {"figcaption", "aria_describedby"} else "medium",
            }
        elif record.get("alt"):
            record["description"] = record["alt"][:500]
            record["description_meta"] = {
                "source_kind": "alt",
                "source_url": base_url,
                "match_method": "same_image",
                "confidence": "low",
            }
    return images
