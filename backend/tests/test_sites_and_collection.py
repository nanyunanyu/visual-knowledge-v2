"""Tests for multi-scope site collection, cursor preservation on target limits, and exhaustion detection."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Iterator
from urllib.parse import parse_qs, urlparse, urlsplit, urlunsplit

import pytest

from datetime import timedelta
from app import jobs
from app.collection.runner import enqueue_due_scheduled_site, queue_site_collection
from app.collection.verifier import verify_and_save_script
from app.db import db_session, utcnow
from app.db.models import Asset, CollectionRun, Site, SiteScope, SiteAdapter
from app.jobs.service import COLLECT_CIRCUIT_BREAKER_THRESHOLD, COLLECT_FAILURE_BACKOFF_MINUTES
from app.sites import url_utils
from app.sites.service import ScopeCreateInput, SiteCreateInput, add_scope, create_site
from tests.conftest import make_textured_png


@pytest.fixture
def multi_page_gallery(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    orig_norm = url_utils.normalized_url

    def allow_test_loopback(url: str, *, strip_tracking: bool = True) -> str:
        parts = urlsplit((url or "").strip())
        if parts.hostname == "127.0.0.1" and parts.scheme == "http":
            return urlunsplit((parts.scheme, parts.netloc, parts.path or "/", parts.query, ""))
        return orig_norm(url, strip_tracking=strip_tracking)

    monkeypatch.setattr(url_utils, "normalized_url", allow_test_loopback)
    # 3 pages x 4 textured PNGs = 12 distinct images per scope
    blobs = {i: make_textured_png(480, 360, seed=500 + i) for i in range(1, 25)}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_GET(self):
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            if parsed.path == "/gallery":
                scope = qs.get("scope", ["main"])[0]
                page = int(qs.get("page", ["1"])[0])
                offset = 0 if scope == "main" else 12
                start = (page - 1) * 4 + 1
                end = min(start + 3, 12)
                base = f"http://{self.server.server_address[0]}:{self.server.server_address[1]}"
                items = (
                    [
                        {
                            "id": f"{scope}-{idx}",
                            "image_url": f"{base}/img/{offset + idx}.png",
                            "page_url": f"{base}/detail/{scope}/{idx}",
                            "title": f"{scope} Specimen {idx}",
                        }
                        for idx in range(start, end + 1)
                    ]
                    if start <= 12
                    else []
                )
                body = json.dumps({"items": items, "next_page": page + 1 if page < 3 else None}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if parsed.path.startswith("/img/") and parsed.path.endswith(".png"):
                idx = int(parsed.path.removeprefix("/img/").removesuffix(".png"))
                blob = blobs.get(idx)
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


SCOPE_PAGINATED_SCRIPT = """
import json
from urllib.request import urlopen

def collect(ctx):
    entry = ctx["entry_url"].split("&page=")[0].split("?page=")[0]
    sep = "&" if "?" in entry else "?"
    page = int(ctx["cursor"]) if ctx.get("cursor") else 1
    max_pages = int(ctx.get("max_pages") or 2)
    pages_done = 0
    exhausted = False
    while pages_done < max_pages:
        url = f"{entry}{sep}page={page}"
        yield {"event": "page", "url": url, "cursor": str(page + 1)}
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
            next_c = ""
            break
        page = data["next_page"]
        next_c = str(page)
    yield {"event": "done", "next_cursor": next_c, "exhausted": exhausted}
"""


def test_target_images_preserves_cursor_then_resume_exhausts_losslessly(isolated_env: Path, multi_page_gallery: str):
    site = create_site(
        SiteCreateInput(
            name="Three Page Atlas",
            entry_url=f"{multi_page_gallery}/gallery?scope=main",
            estimated_total=12,
            target_subject="基础医学",
            auto_process_ai=False,
        )
    )
    site_id = site["id"]
    verify_and_save_script(site_id, script_code=SCOPE_PAGINATED_SCRIPT, strategy_summary="paginated scope script")

    # Run 1: stop at target_images=5 (across page 1 [4 items] and page 2 [item #1])
    queued1 = queue_site_collection(site_id, trigger_kind="initial", target_images=5, max_pages=10)
    jobs.execute(queued1["job_id"], heartbeat=False)
    res1 = jobs.get(queued1["job_id"])["result"]
    assert res1["site_status"] == "partial"
    assert res1["run_status"] == "partial"

    with db_session() as db:
        s = db.get(Site, site_id)
        sc = db.query(SiteScope).filter(SiteScope.site_id == site_id).one()
        r1 = db.get(CollectionRun, queued1["run_id"])
        assert s is not None and s.ingested_count == 5 and s.collection_status == "partial"
        assert sc.status == "partial" and sc.cursor == "2"  # Page 1 complete -> cursor at page 2 without skipping items 6..8
        assert r1 is not None and r1.items_ingested == 5

    # Run 2: resume from preserved cursor="2" with no limit -> ingests remaining 7 items cleanly -> total 12 exhausted
    queued2 = queue_site_collection(site_id, trigger_kind="resume", target_images=0, max_pages=10)
    jobs.execute(queued2["job_id"], heartbeat=False)
    res2 = jobs.get(queued2["job_id"])["result"]
    assert res2["site_status"] == "exhausted"
    assert res2["run_status"] == "succeeded"

    with db_session() as db:
        s = db.get(Site, site_id)
        sc = db.query(SiteScope).filter(SiteScope.site_id == site_id).one()
        assert db.query(Asset).filter(Asset.source_site_id == site_id).count() == 12
        assert s is not None and s.ingested_count == 12 and s.collection_status == "exhausted"
        assert sc.status == "exhausted" and sc.cursor == ""
        # Collection decoupled from AI by default
        assert db.query(Asset).count() == 12


def test_coverage_guard_marks_suspect_incomplete_and_multi_scope_tracking(isolated_env: Path, multi_page_gallery: str):
    site = create_site(
        SiteCreateInput(
            name="Underestimated Guard Site",
            entry_url=f"{multi_page_gallery}/gallery?scope=main",
            estimated_total=500,  # Expect 500, but site only has 12 items -> < 20%
        )
    )
    site_id = site["id"]
    verify_and_save_script(site_id, script_code=SCOPE_PAGINATED_SCRIPT, strategy_summary="guard check script")
    add_scope(site_id, ScopeCreateInput(scope_key="secondary", label="Secondary Wing", entry_url=f"{multi_page_gallery}/gallery?scope=alt", estimated_items=12))

    # Collect ONLY default scope first -> secondary stays pending -> site status must stay partial
    with db_session() as db:
        default_sc = db.query(SiteScope).filter(SiteScope.site_id == site_id, SiteScope.scope_key == "default").one()
        default_id = default_sc.id

    q1 = queue_site_collection(site_id, trigger_kind="manual", scope_ids=[default_id], max_pages=10)
    jobs.execute(q1["job_id"], heartbeat=False)
    r1 = jobs.get(q1["job_id"])["result"]
    assert r1["site_status"] == "partial"

    # Now collect remaining pending scope ("secondary") -> all scopes exhausted -> only 24/500 discovered -> suspect_incomplete!
    q2 = queue_site_collection(site_id, trigger_kind="resume", max_pages=10)
    jobs.execute(q2["job_id"], heartbeat=False)
    r2 = jobs.get(q2["job_id"])["result"]
    assert r2["site_status"] == "suspect_incomplete"

    with db_session() as db:
        s = db.get(Site, site_id)
        assert s is not None and s.needs_coverage_check is True and s.ingested_count == 24


FAIL_ON_PAGE_3_SCRIPT = """
import json
from urllib.request import urlopen

def collect(ctx):
    entry = ctx["entry_url"].split("&page=")[0].split("?page=")[0]
    sep = "&" if "?" in entry else "?"
    page = int(ctx["cursor"]) if ctx.get("cursor") else 1
    max_pages = int(ctx.get("max_pages") or 2)
    pages_done = 0
    exhausted = False
    next_c = str(page)
    while pages_done < max_pages:
        if page >= 3:
            raise RuntimeError("HTTP Error 403: Forbidden on page 3")
        url = f"{entry}{sep}page={page}"
        yield {"event": "page", "url": url, "cursor": str(page + 1)}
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
            next_c = ""
            break
        page = data["next_page"]
        next_c = str(page)
    yield {"event": "done", "next_cursor": next_c, "exhausted": exhausted}
"""


def test_mid_run_failure_persists_slice_checkpoint_and_circuit_breaks_after_backoff(
    isolated_env: Path, multi_page_gallery: str
):
    from app.sites.adapters import save_adapter_version

    site = create_site(
        SiteCreateInput(
            name="Failing Page 3 Atlas",
            entry_url=f"{multi_page_gallery}/gallery?scope=main",
            estimated_total=12,
            target_subject="基础医学",
            auto_process_ai=False,
        )
    )
    site_id = site["id"]
    # Model an already-active legacy collector; new unverified activation is blocked.
    legacy = save_adapter_version(site_id, script_code=FAIL_ON_PAGE_3_SCRIPT, strategy_summary="fails on page 3")
    with db_session() as db:
        db.get(Site, site_id).active_adapter_id = legacy["id"]
        db.get(SiteAdapter, legacy["id"]).verification_policy_version = 1
    with db_session() as db:
        s = db.get(Site, site_id)
        assert s is not None
        s.schedule_enabled = True
        s.next_run_at = utcnow() - timedelta(minutes=1)

    # Run 1: Slice 1 (pages 1-2) succeeds and checkpoints cursor="3"; Slice 2 (page 3) raises 403.
    q1 = queue_site_collection(site_id, trigger_kind="manual", max_pages=10)
    jobs.execute(q1["job_id"], heartbeat=False)
    assert jobs.get(q1["job_id"])["status"] == "failed"

    now = utcnow()
    with db_session() as db:
        s = db.get(Site, site_id)
        sc = db.query(SiteScope).filter(SiteScope.site_id == site_id).one()
        r1 = db.get(CollectionRun, q1["run_id"])
        assert r1 is not None and r1.status == "failed"
        assert r1.pages_scanned == 2 and r1.items_discovered == 8 and r1.items_ingested == 8
        assert sc.status == "partial" and sc.cursor == "3"
        assert sc.pages_scanned == 2 and sc.discovered_items == 8 and sc.ingested_items == 8
        assert "403" in sc.last_error
        assert s is not None and s.collection_status == "partial"
        assert s.next_run_at is not None and s.next_run_at > now + timedelta(minutes=COLLECT_FAILURE_BACKOFF_MINUTES[0] - 1)
        assert "连续失败 1 次" in s.exhaustion_reason

    # Scheduled dispatcher MUST NOT immediately re-enqueue because next_run_at was backed off.
    assert enqueue_due_scheduled_site() is None

    # Failures 2..5 escalate backoff and trip the circuit breaker on failure #5.
    for failure_num in range(2, COLLECT_CIRCUIT_BREAKER_THRESHOLD + 1):
        q = queue_site_collection(site_id, trigger_kind="manual", max_pages=10)
        jobs.execute(q["job_id"], heartbeat=False)
        assert jobs.get(q["job_id"])["status"] == "failed"
        with db_session() as db:
            s = db.get(Site, site_id)
            sc = db.query(SiteScope).filter(SiteScope.site_id == site_id).one()
            assert sc.status == "partial" and sc.cursor == "3"
            assert s is not None
            if failure_num < COLLECT_CIRCUIT_BREAKER_THRESHOLD:
                expected_min = COLLECT_FAILURE_BACKOFF_MINUTES[min(failure_num - 1, len(COLLECT_FAILURE_BACKOFF_MINUTES) - 1)]
                assert s.collection_status == "partial"
                assert s.next_run_at is not None and s.next_run_at > utcnow() + timedelta(minutes=expected_min - 1)
                assert f"连续失败 {failure_num} 次" in s.exhaustion_reason
            else:
                assert s.collection_status == "blocked"
                assert "熔断" in s.exhaustion_reason
                assert s.next_run_at is not None and s.next_run_at > utcnow() + timedelta(hours=23)

    # Even if next_run_at is forced due, a circuit-broken ("blocked") site is NOT auto-scheduled.
    with db_session() as db:
        s = db.get(Site, site_id)
        assert s is not None
        s.next_run_at = utcnow() - timedelta(minutes=5)
    assert enqueue_due_scheduled_site() is None

    # After fixing and activating a verified script, site recovers and resumes cleanly from cursor="3".
    verify_and_save_script(site_id, script_code=SCOPE_PAGINATED_SCRIPT, strategy_summary="fixed script")
    q_resume = queue_site_collection(site_id, trigger_kind="resume", max_pages=10)
    jobs.execute(q_resume["job_id"], heartbeat=False)
    res = jobs.get(q_resume["job_id"])["result"]
    assert res["site_status"] == "exhausted"

    with db_session() as db:
        s = db.get(Site, site_id)
        sc = db.query(SiteScope).filter(SiteScope.site_id == site_id).one()
        assert db.query(Asset).filter(Asset.source_site_id == site_id).count() == 12
        assert s is not None and s.ingested_count == 12 and s.collection_status == "exhausted"
        assert sc.status == "exhausted" and sc.cursor == ""

