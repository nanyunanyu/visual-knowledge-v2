"""Tests for 4-stage strict script verification and git collector sync."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Iterator
from urllib.parse import parse_qs, urlparse, urlsplit, urlunsplit

import pytest

from app.collection.verifier import dry_run_verify_script, verify_and_save_script
from app.commands.sync_collectors import sync_collectors
from app.db import db_session
from app.db.models import Site, SiteAdapter
from app.sites import url_utils
from app.sites.service import SiteCreateInput, create_site
from tests.conftest import make_textured_png


@pytest.fixture
def mock_gallery_server(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    orig_norm = url_utils.normalized_url

    def allow_test_loopback(url: str, *, strip_tracking: bool = True) -> str:
        parts = urlsplit((url or "").strip())
        if parts.hostname == "127.0.0.1" and parts.scheme == "http":
            return urlunsplit((parts.scheme, parts.netloc, parts.path or "/", parts.query, ""))
        return orig_norm(url, strip_tracking=strip_tracking)

    monkeypatch.setattr(url_utils, "normalized_url", allow_test_loopback)
    images = {i: make_textured_png(480, 360, seed=100 + i) for i in range(1, 9)}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_GET(self):
            parsed = urlparse(self.path)
            if parsed.path == "/api/items":
                page = int(parse_qs(parsed.query).get("page", ["1"])[0])
                start = (page - 1) * 4 + 1
                end = min(start + 3, 8)
                items = (
                    [
                        {
                            "id": idx,
                            "image_url": f"http://{self.server.server_address[0]}:{self.server.server_address[1]}/img/{idx}.png",
                            "page_url": f"http://{self.server.server_address[0]}:{self.server.server_address[1]}/item/{idx}",
                            "title": f"Specimen {idx}",
                        }
                        for idx in range(start, end + 1)
                    ]
                    if start <= 8
                    else []
                )
                body = json.dumps({"items": items, "next_page": page + 1 if page < 2 else None}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if parsed.path.startswith("/img/") and parsed.path.endswith(".png"):
                idx = int(parsed.path.removeprefix("/img/").removesuffix(".png"))
                blob = images.get(idx)
                if not blob:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(blob)))
                self.end_headers()
                self.wfile.write(blob)
                return
            self.send_error(404)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{srv.server_port}"
    finally:
        srv.shutdown()
        srv.server_close()


GOOD_PAGINATED_SCRIPT = """
import json
from urllib.request import urlopen

def collect(ctx):
    base = ctx["entry_url"].split("/api/")[0]
    page = int(ctx["cursor"]) if ctx.get("cursor") else 1
    max_pages = int(ctx.get("max_pages") or 2)
    pages_done = 0
    exhausted = False
    while pages_done < max_pages:
        url = f"{base}/api/items?page={page}"
        yield {"event": "page", "url": url}
        data = json.loads(urlopen(url, timeout=10).read().decode("utf-8"))
        for row in data["items"]:
            yield {
                "event": "item",
                "stable_id": str(row["id"]),
                "image_url": row["image_url"],
                "page_url": row["page_url"],
                "title": row["title"],
            }
        pages_done += 1
        if not data.get("next_page"):
            exhausted = True
            page_next = ""
            break
        page = data["next_page"]
        page_next = str(page)
    yield {"event": "done", "next_cursor": "" if exhausted else page_next, "exhausted": exhausted}
"""


STALLED_CURSOR_SCRIPT = """
import json
from urllib.request import urlopen

def collect(ctx):
    base = ctx["entry_url"].split("/api/")[0]
    # Bug: ignores ctx["cursor"] and always fetches page 1 while emitting next_cursor="2"
    url = f"{base}/api/items?page=1"
    yield {"event": "page", "url": url}
    data = json.loads(urlopen(url, timeout=10).read().decode("utf-8"))
    for row in data["items"]:
        yield {"event": "item", "stable_id": str(row["id"]), "image_url": row["image_url"], "page_url": row["page_url"]}
    yield {"event": "done", "next_cursor": "2", "exhausted": False}
"""


def test_verifier_passes_advancing_script_and_rejects_stalled_cursor(isolated_env: Path, mock_gallery_server: str):
    site = create_site(SiteCreateInput(name="Mock Atlas", entry_url=f"{mock_gallery_server}/api/items?page=1", estimated_total=8))
    site_id = site["id"]

    # Bad AST fails immediately
    with pytest.raises(ValueError):
        dry_run_verify_script(site_id, script_code="def wrong_name(): pass")

    # Good script passes all 4 checks
    report = dry_run_verify_script(site_id, script_code=GOOD_PAGINATED_SCRIPT)
    assert report["verification_status"] == "verified"
    assert report["valid_sample_count"] >= 4
    assert report["cursor_resume_check"]["passed"] is True

    # Stalled cursor fails cursor resume check and becomes 'suspect' (still non-verified, not auto-activated)
    bad_report = dry_run_verify_script(site_id, script_code=STALLED_CURSOR_SCRIPT)
    assert bad_report["verification_status"] == "suspect"
    assert bad_report["cursor_resume_check"]["passed"] is False

    saved = verify_and_save_script(
        site_id,
        script_code=GOOD_PAGINATED_SCRIPT,
        strategy_summary="JSON API paginated collector",
    )
    assert saved["verification_status"] == "verified"
    assert saved["site_status"] == "script_ready"

    with db_session() as db:
        s = db.get(Site, site_id)
        assert s is not None and s.collection_status == "script_ready" and s.active_adapter_id == saved["adapter_id"]


def test_verifier_flags_premature_exhausted_against_estimated_total(isolated_env: Path, mock_gallery_server: str):
    site = create_site(SiteCreateInput(name="Big Atlas", entry_url=f"{mock_gallery_server}/api/items?page=1", estimated_total=200))
    premature = """
import json
from urllib.request import urlopen

def collect(ctx):
    base = ctx["entry_url"].split("/api/")[0]
    url = f"{base}/api/items?page=1"
    yield {"event": "page", "url": url}
    data = json.loads(urlopen(url, timeout=10).read().decode("utf-8"))
    for row in data["items"][:2]:
        yield {"event": "item", "stable_id": str(row["id"]), "image_url": row["image_url"], "page_url": row["page_url"]}
    yield {"event": "done", "next_cursor": "", "exhausted": True}
"""
    report = dry_run_verify_script(site["id"], script_code=premature)
    assert report["verification_status"] == "suspect"
    assert "exhausted=True" in report["cursor_resume_check"]["reason"]


def test_sync_collectors_is_idempotent(isolated_env: Path):
    first = sync_collectors()
    assert first["synced"] >= 2
    slugs = {item["slug"] for item in first["items"]}
    assert {"nih-bioart", "wikimedia-commons-anatomy"}.issubset(slugs)

    second = sync_collectors()
    assert all(item["action"] == "unchanged" for item in second["items"])
    with db_session() as db:
        assert db.query(SiteAdapter).count() >= 2
