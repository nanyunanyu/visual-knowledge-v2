"""Tests for 4-stage strict script verification and git collector sync."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Iterator
from urllib.parse import parse_qs, urlparse, urlsplit, urlunsplit

import pytest

from fastapi.testclient import TestClient

from app import jobs
from app.collection.verifier import dry_run_verify_script, verify_and_save_script
from app.commands.sync_collectors import sync_collectors
from app.db import db_session
from app.db.models import Site, SiteAdapter
from app.errors import BusinessError
from app.llm import client as llm_client
from app.main import app
from app.sites import url_utils
from app.sites.service import SiteCreateInput, SitePatchInput, create_site, patch_site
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


def test_site_author_exposes_live_progress_failure_and_cancellation(
    pi_transcript, isolated_env: Path, mock_gallery_server: str, monkeypatch: pytest.MonkeyPatch
):
    client = TestClient(app)
    monkeypatch.setenv("AGENT_API_BASE_URL", "https://api.example.invalid/v1")
    monkeypatch.setenv("AGENT_API_KEY", "test-agent-key")
    monkeypatch.setenv("AGENT_MAIN_MODEL", "gpt-test-main")
    monkeypatch.setenv("AGENT_SUB_MODEL", "gpt-test-sub")
    site = create_site(
        SiteCreateInput(name="Author Progress Atlas", entry_url=f"{mock_gallery_server}/api/items?page=1", estimated_total=8)
    )
    site_id = site["id"]
    patch_site(site_id, SitePatchInput(collection_status="mapped"))

    r_queue = client.post(f"/api/v1/sites/{site_id}/author")
    assert r_queue.status_code == 202
    job_id = r_queue.json()["job_id"]

    # Queued state visible in both list and detail endpoints
    r_list_queued = client.get("/api/v1/sites")
    assert r_list_queued.status_code == 200
    row_queued = r_list_queued.json()["items"][0]
    assert row_queued["active_job"]["id"] == job_id
    assert row_queued["active_job"]["kind"] == "site_author"
    assert row_queued["active_job"]["status"] == "queued"

    observed_snapshots: list[dict] = []
    llm_calls = {"count": 0}

    def fake_provider_request(url: str, api_key: str, action: str, body=None, *, timeout: int = 120):
        llm_calls["count"] += 1
        snap = client.get(f"/api/v1/sites/{site_id}").json()["active_job"]
        observed_snapshots.append(snap)
        is_mapping = body["text"]["format"]["name"] == "site_manifest"
        receipts = [json.loads(i["output"]) for i in body["input"] if i.get("type") == "function_call_output"]
        evidence = [r["evidence_id"] for r in receipts if r.get("evidence_id")]
        if not evidence:
            calls = [{"type": "function_call", "call_id": "probe", "name": "probe_http", "arguments": json.dumps({"url": f"{mock_gallery_server}/api/items?page=1"})}]
            if not is_mapping:
                calls.append({"type": "function_call", "call_id": "trial", "name": "test_collector_script", "arguments": json.dumps({"script_code": GOOD_PAGINATED_SCRIPT, "entry_url": f"{mock_gallery_server}/api/items?page=1"})})
            return {"output": calls}
        answer = {"status": "ready", "evidence_ids": evidence, "strategy_summary": "JSON API 分页采集", "media_hosts": ["127.0.0.1"], "notes": "ok"}
        if is_mapping:
            answer.update(estimated_total=8, scopes=[{"scope_key": "default", "label": "图库", "entry_url": f"{mock_gallery_server}/api/items?page=1", "estimated_items": 8, "structure_key": "json-pages", "evidence_ids": evidence, "extraction": {"kind": "json", "items_path": "items", "image_path": "image_url", "next_path": "next_page"}}])
        else:
            answer["script_code"] = GOOD_PAGINATED_SCRIPT
        return {"output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(answer)}]}]}

    monkeypatch.setattr(llm_client, "provider_request", fake_provider_request)

    jobs.execute(job_id, heartbeat=False)

    assert len(observed_snapshots) == 4
    assert all(s["status"] == "running" for s in observed_snapshots)
    assert observed_snapshots[0]["progress"]["stage"] == "mapping"
    assert observed_snapshots[2]["progress"]["stage"] == "authoring"
    assert observed_snapshots[2]["processed"] == 1
    assert observed_snapshots[2]["total"] == 50
    assert "第 1/50 轮" in observed_snapshots[2]["progress"]["detail"]
    assert observed_snapshots[3]["processed"] == 2
    assert "试跑 1 次" in observed_snapshots[3]["progress"]["detail"]

    r_done = client.get(f"/api/v1/sites/{site_id}")
    assert r_done.status_code == 200
    done_detail = r_done.json()
    assert done_detail["active_job"] is None
    assert done_detail["latest_prep_job"]["status"] == "completed"
    assert done_detail["collection_status"] == "script_ready"
    assert done_detail["active_adapter_id"]

    # Failure path: error is recorded on latest_prep_job and site.last_error without breaking status
    site2 = create_site(
        SiteCreateInput(name="Author Fail Atlas", entry_url=f"{mock_gallery_server}/api/items?page=1&v=2", estimated_total=8)
    )
    site2_id = site2["id"]
    patch_site(site2_id, SitePatchInput(collection_status="mapped"))

    def failing_provider_request(*args, **kwargs):
        raise BusinessError(502, "模拟模型网关超时")

    monkeypatch.setattr(llm_client, "provider_request", failing_provider_request)
    r_queue2 = client.post(f"/api/v1/sites/{site2_id}/author")
    assert r_queue2.status_code == 202
    job2_id = r_queue2.json()["job_id"]
    jobs.execute(job2_id, heartbeat=False)

    detail2 = client.get(f"/api/v1/sites/{site2_id}").json()
    assert detail2["active_job"] is None
    assert detail2["collection_status"] == "mapped"
    assert "模拟模型网关超时" in detail2["last_error"]
    assert detail2["latest_prep_job"]["status"] == "failed"
    assert "模拟模型网关超时" in detail2["latest_prep_job"]["error"]

    # Cancellation path: queued job can be cancelled and unblocks new queueing
    r_queue3 = client.post(f"/api/v1/sites/{site2_id}/author")
    assert r_queue3.status_code == 202
    job3_id = r_queue3.json()["job_id"]
    r_cancel = client.post(f"/api/v1/jobs/{job3_id}/cancel")
    assert r_cancel.status_code == 200
    assert r_cancel.json()["status"] == "cancelled"
    detail3 = client.get(f"/api/v1/sites/{site2_id}").json()
    assert detail3["active_job"] is None
    assert detail3["latest_prep_job"]["status"] == "cancelled"

    # Running job cancellation triggers LeaseLost cleanly on next step
    r_queue4 = client.post(f"/api/v1/sites/{site2_id}/author")
    job4_id = r_queue4.json()["job_id"]

    def cancel_mid_run(*args, **kwargs):
        res = client.post(f"/api/v1/jobs/{job4_id}/cancel")
        assert res.status_code == 200
        return {
            "output": [
                {
                    "type": "function_call",
                    "call_id": "call_cancel_1",
                    "name": "probe_http",
                    "arguments": json.dumps({"url": f"{mock_gallery_server}/api/items?page=1"}),
                }
            ]
        }

    monkeypatch.setattr(llm_client, "provider_request", cancel_mid_run)
    jobs.execute(job4_id, heartbeat=False)
    detail4 = client.get(f"/api/v1/sites/{site2_id}").json()
    assert detail4["active_job"] is None
    assert detail4["latest_prep_job"]["id"] == job4_id
    assert detail4["latest_prep_job"]["status"] == "cancelled"
