"""Canonical URL normalization, host extraction, and site slug helpers."""
from __future__ import annotations

import hashlib
import ipaddress
import re
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from .. import constants


def normalized_url(url: str, *, strip_tracking: bool = True) -> str:
    cleaned = (url or "").strip()
    if not cleaned or len(cleaned) > 4000 or "\\" in cleaned or any(ord(ch) <= 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError("无效的公开网址")
    parts = urlsplit(cleaned)
    if parts.scheme not in {"https", "http"} or not parts.hostname or parts.username is not None or parts.password is not None:
        raise ValueError("仅支持公开 HTTP(S) 网址")
    if parts.port not in {None, 443 if parts.scheme == "https" else 80}:
        raise ValueError("仅支持标准 HTTP(S) 端口")
    hostname = parts.hostname.rstrip(".").encode("idna").decode("ascii").lower()
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        if "." not in hostname or not re.fullmatch(r"[a-z0-9.-]+", hostname):
            raise ValueError("无效的公开域名") from None
    else:
        if not address.is_global:
            raise ValueError("来源解析到非公网地址，已阻止访问")
        if address.version == 6:
            hostname = f"[{hostname}]"
    query = parts.query
    if strip_tracking:
        query = urlencode(
            [
                (k, v)
                for k, v in parse_qsl(query, keep_blank_values=True)
                if not k.lower().startswith("utm_") and k.lower() not in {"gclid", "fbclid"}
            ]
        )
    return urlunsplit((parts.scheme, hostname, parts.path or "/", query, ""))


def url_key(url: str) -> str:
    fragment = urlsplit(url).fragment
    suffix = "#" + fragment if re.fullmatch(r"element-\d+", fragment) else ""
    return "url:" + normalized_url(url) + suffix


def url_host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().rstrip(".")


def linked_url(base: str, path: str) -> str | None:
    try:
        return normalized_url(urljoin(base, path), strip_tracking=False) if path else None
    except (ValueError, UnicodeError):
        return None


def make_slug(name: str, unique_seed: str) -> str:
    ascii_part = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")[:40]
    suffix = hashlib.sha256(unique_seed.encode("utf-8")).hexdigest()[:8]
    return f"{ascii_part}-{suffix}" if ascii_part else f"site-{suffix}"


def parse_disciplines(raw: str | list[str] | None) -> list[str]:
    if isinstance(raw, list):
        tokens = [str(x).strip() for x in raw if str(x).strip()]
    else:
        tokens = [t.strip() for t in re.split(r"[,，、;/|\s]+", str(raw or "")) if t.strip()]
    known = [d for d in constants.VISION_CATEGORIES if d in tokens or any(d in tok for tok in tokens)]
    if known:
        return list(dict.fromkeys(known))
    return list(dict.fromkeys(tokens[:10]))
