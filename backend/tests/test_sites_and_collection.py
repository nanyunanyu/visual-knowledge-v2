"""Tests for multi-scope site collection, cursor preservation on target limits, and exhaustion detection."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Iterator
from urllib.parse import parse_qs, urlparse, urlsplit, urlunsplit

import pytest
from fastapi.testclient import TestClient

from datetime import timedelta
from app import jobs
from app.collection import mapper, preparation, sandbox_client, script_author
from app.collection.runner import enqueue_due_scheduled_site, queue_site_collection
from app.collection.verifier import verify_and_save_script
from app.db import db_session, utcnow
from app.db.models import AppSetting, Asset, CollectionRun, PreparationReport, Site, SiteScope, SiteAdapter
from app.errors import BusinessError
from app.jobs.service import COLLECT_CIRCUIT_BREAKER_THRESHOLD, COLLECT_FAILURE_BACKOFF_MINUTES
from app.main import app
from app.sites import url_utils
from app.sites.service import ScopeCreateInput, SiteCreateInput, SitePatchInput, add_scope, create_site, patch_site
from tests.conftest import make_textured_png


def test_access_gate_groups_site_as_blocked_and_preserves_progress(isolated_env: Path, monkeypatch):
    client = TestClient(app)
    locked = create_site(SiteCreateInput(name="Login Atlas", entry_url="https://login.example.org/"))
    ordinary = create_site(SiteCreateInput(name="Slow Atlas", entry_url="https://slow.example.org/"))
    for site in (locked, ordinary):
        patch_site(site["id"], SitePatchInput(collection_status="mapped"))
    monkeypatch.setattr(mapper, "map_site", lambda *args, **kwargs: {"status": "mapped", "manifest": {"status": "ready"}})

    def login_wall(*args, **kwargs):
        probe = kwargs["toolbox"].call("probe_http", {})
        return {"status": "manual", "notes": "需要登录后查看图库", "evidence_ids": [probe["evidence_id"]]}

    monkeypatch.setattr(sandbox_client, "probe_http", lambda *args, **kwargs: {"status": 401})
    monkeypatch.setattr(script_author.llm_agent, "run_agent_tool_loop", login_wall)
    author = client.post(f"/api/v1/sites/{locked['id']}/author").json()
    jobs.execute(author["job_id"], heartbeat=False)
    assert jobs.get(author["job_id"])["error_code"] == 409

    def time_out(*args, **kwargs):
        raise BusinessError(408, "准备任务已达到时间预算")

    monkeypatch.setattr(script_author.llm_agent, "run_agent_tool_loop", time_out)
    author = client.post(f"/api/v1/sites/{ordinary['id']}/author").json()
    jobs.execute(author["job_id"], heartbeat=False)

    blocked = client.get("/api/v1/sites", params={"status": "blocked"}).json()
    assert [site["id"] for site in blocked["items"]] == [locked["id"]]
    assert blocked["filter_status_counts"] == {"blocked": 1, "mapped": 1}
    assert client.get("/api/v1/dashboard").json()["site_statuses"] == {"blocked": 1, "mapped": 1}
    detail = client.get(f"/api/v1/sites/{locked['id']}").json()
    assert detail["collection_status"] == "blocked"
    assert "需要登录后查看图库" in detail["access_block_reason"]
    with db_session() as db:
        assert db.get(Site, locked["id"]).collection_status == "mapped"

    for action in ("queue_collect", "queue_map_and_author"):
        batch = client.post("/api/v1/sites/bulk", json={"site_ids": [locked["id"]], "action": action}).json()
        assert batch["queued"] == []
        assert batch["skipped"][0]["site_id"] == locked["id"]

    patched = patch_site(ordinary["id"], SitePatchInput(access_policy="manual"))
    assert patched["collection_status"] == "blocked"
    assert client.post(f"/api/v1/sites/{ordinary['id']}/author").status_code == 409
    assert patch_site(ordinary["id"], SitePatchInput(access_policy="auto"))["collection_status"] == "mapped"


@pytest.mark.parametrize("action,http_status", [("map", 200), ("author", 200), ("author", 403), ("collect", 200)])
def test_probe_limit_is_a_preparation_failure_not_an_access_block(isolated_env, monkeypatch, action, http_status):
    client = TestClient(app)
    site = create_site(SiteCreateInput(name="Public Atlas", entry_url="https://atlas.example.org/"))
    with db_session() as db:
        db.add(AppSetting(key="collector.prepare_probe_limit", value="4"))
    def probe(url, **kwargs):
        return {"status": http_status if url.endswith("/charts") else 200}

    monkeypatch.setattr(sandbox_client, "probe_http", probe)

    def incomplete(*args, toolbox, stage, schema, **kwargs):
        assert "incomplete" in schema["properties"]["status"]["enum"]
        if stage == "mapping" and action != "map":
            return {"status": "ready", "evidence_ids": [preparation.current().receipts[0]["id"]]}
        probe = toolbox.call("probe_http", {"url": "https://atlas.example.org/charts"})
        assert probe["probes_remaining"] == 0
        with pytest.raises(BusinessError, match="验收预留 2 次"):
            toolbox.call("probe_http", {})
        return {
            "status": "incomplete" if action == "collect" else "manual",
            "notes": "缺少图表栏目凭据，未发现登录限制",
            "evidence_ids": [probe["evidence_id"]],
        }

    monkeypatch.setattr(script_author.llm_agent, "run_agent_tool_loop", incomplete)
    path = f"/api/v1/sites/{site['id']}"
    job_id = client.post(f"{path}/{action}").json()["job_id"]
    jobs.execute(job_id, heartbeat=False)
    job = jobs.get(job_id)
    assert job["status"] == "failed" and job["error_code"] == 422
    assert "探测预算已耗尽" in job["error"] and "图表栏目" in job["error"]
    detail = client.get(path).json()
    assert not detail["access_block_reason"] and not detail["active_adapter_id"]
    assert detail["collection_status"] == ("discovered" if action == "map" else "mapped")
    with db_session() as db:
        report = db.query(PreparationReport).filter_by(job_id=job_id).one()
        assert report.data["budget"]["probes"] == 2
        assert report.data["stop_reason"] == job["error"]


@pytest.mark.parametrize("action,status,final_path,blocked", [
    ("map", 200, "/login", True),
    ("map", 403, "/", True),
    ("author", 403, "/", True),
    ("author", 401, "/", True),
    ("map", 400, "/", False),
    ("map", 200, "/", False),
])
def test_manual_mapping_requires_access_evidence(isolated_env, monkeypatch, action, status, final_path, blocked):
    base = "https://gallery.example.org"
    site = create_site(SiteCreateInput(name="Gallery", entry_url=base + "/"))
    monkeypatch.setattr(sandbox_client, "probe_http", lambda *args, **kwargs: {
        "status": status, "final_url": base + final_path,
    })

    def manual(*args, **kwargs):
        receipt = preparation.current().receipts[0]
        return {
            "status": "manual", "notes": "需要登录", "evidence_ids": [receipt["id"]],
            "scopes": [{"entry_url": base + "/", "evidence_ids": [receipt["id"]]}],
        }

    monkeypatch.setattr(mapper.llm_agent, "run_agent_tool_loop", manual)
    client = TestClient(app)
    path = f"/api/v1/sites/{site['id']}"
    job_id = client.post(f"{path}/{action}").json()["job_id"]
    jobs.execute(job_id, heartbeat=False)
    detail = client.get(path).json()
    assert bool(detail["access_block_reason"]) == blocked
    assert (detail["collection_status"] == "blocked") == blocked
    if blocked:
        with db_session() as db:
            report = db.query(PreparationReport).filter_by(job_id=job_id).one()
            assert report.status == "blocked"
            assert "需要登录" in report.data["stop_reason"]
    if action == "author":
        assert jobs.get(job_id)["error_code"] == 409
    if not blocked:
        assert "缺少可核实的访问限制凭据" in jobs.get(job_id)["error"]


def test_incomplete_repair_keeps_candidate_without_blocking_site(isolated_env, monkeypatch):
    site = create_site(SiteCreateInput(name="Repair Atlas", entry_url="https://repair.example.org/"))
    monkeypatch.setattr(mapper, "map_site", lambda *args, **kwargs: {"status": "mapped", "manifest": {"status": "ready"}})
    replies = iter([
        {"status": "ready", "script_code": "def collect(ctx): yield {}"},
        {"status": "manual", "notes": "仍缺分页证据", "evidence_ids": ["invented"]},
    ])
    monkeypatch.setattr(script_author.llm_agent, "run_agent_tool_loop", lambda *args, **kwargs: next(replies))
    monkeypatch.setattr(sandbox_client, "validate_script", lambda code: None)
    monkeypatch.setattr(script_author.verifier, "verify_and_save_script", lambda *args, **kwargs: {
        "verification_status": "suspect", "activated": False, "adapter_id": "candidate", "report": {},
    })
    result = script_author.author_site_script(site["id"])
    assert result["adapter_id"] == "candidate" and not result["activated"]
    assert "脚本编写未完成" in result["stop_reason"] and "仍缺分页证据" in result["stop_reason"]


def test_login_gate_pauses_automatic_collection_with_existing_progress(isolated_env: Path, monkeypatch):
    site = create_site(SiteCreateInput(
        name="Private Atlas", entry_url="https://private.example.org/", schedule_enabled=True,
    ))
    site_id = site["id"]
    with db_session() as db:
        db.add(SiteAdapter(id="private-adapter", site_id=site_id, version=1, script_code="stub"))
        record = db.get(Site, site_id)
        record.active_adapter_id = "private-adapter"
        record.ingested_count = 2
        record.collection_status = "partial"
        scope = db.query(SiteScope).filter_by(site_id=site_id).one()
        scope.cursor = "next-page"

    monkeypatch.setattr(
        sandbox_client, "run_script",
        lambda *args, **kwargs: {"gates": [{"reason": "login", "message": "需要登录"}]},
    )
    run = queue_site_collection(site_id, trigger_kind="manual")
    jobs.execute(run["job_id"], heartbeat=False)
    assert jobs.get(run["job_id"])["result"]["site_status"] == "blocked"
    assert enqueue_due_scheduled_site() is None
    client = TestClient(app)
    assert client.get("/api/v1/sites/resume-partial/preview").json()["count"] == 0
    site = client.get(f"/api/v1/sites/{site_id}").json()
    assert site["collection_status"] == "blocked"
    assert site["scopes"][0]["cursor"] == "next-page"
    assert "需要登录" in site["access_block_reason"]


def test_resume_filtered_partial_sites_and_facet_counts(isolated_env: Path):
    def make_site(key, *, category="Atlas", status="partial", coverage=True, enabled=True, policy="auto"):
        created = create_site(SiteCreateInput(
            name=f"Atlas {key}", entry_url=f"https://{key}.example.org/",
            category=category, access_policy=policy,
        ))
        with db_session() as db:
            site = db.get(Site, created["id"])
            adapter_id = f"adapter-{key}"
            db.add(SiteAdapter(id=adapter_id, site_id=site.id, version=1, enabled=enabled))
            site.active_adapter_id = adapter_id
            site.collection_status = status
            site.needs_coverage_check = coverage
        return created["id"]

    first = make_site("first")
    second = make_site("second")
    changed = make_site("changed")
    ready = make_site("ready", status="script_ready")
    wrong_category = make_site("wrong-category", category="Other")
    wrong_coverage = make_site("wrong-coverage", coverage=False)
    manual = make_site("manual", policy="manual")
    disabled = make_site("disabled", enabled=False)
    active = make_site("active")
    queue_site_collection(active)

    client = TestClient(app)
    filters = {"q": "Atlas", "category": "Atlas", "needs_coverage_check": True}
    response = client.get("/api/v1/sites", params={**filters, "status": "partial", "limit": 1})
    assert response.status_code == 200
    assert response.json()["total"] == 5
    assert len(response.json()["items"]) == 1
    assert response.json()["filter_status_counts"] == {"partial": 5, "blocked": 1, "script_ready": 1}
    assert response.json()["status_counts"] == {"partial": 7, "blocked": 1, "script_ready": 1}

    preview = client.get("/api/v1/sites/resume-partial/preview", params=filters)
    assert preview.status_code == 200
    assert set(preview.json()["site_ids"]) == {first, second, changed}
    assert preview.json()["count"] == 3

    patch_site(changed, SitePatchInput(category="Other"))
    added = make_site("added")
    payload = {
        **filters,
        "site_ids": [*preview.json()["site_ids"], first, ready, wrong_category, wrong_coverage, manual, disabled, active],
    }
    submitted = client.post("/api/v1/sites/resume-partial", json=payload)
    assert submitted.status_code == 202
    assert submitted.json()["queued"] == 2
    assert {run["site_id"] for run in submitted.json()["runs"]} == {first, second}
    assert {item["site_id"] for item in submitted.json()["skipped"]} == {
        changed, ready, wrong_category, wrong_coverage, manual, disabled, active,
    }
    assert client.post("/api/v1/sites/resume-partial", json=payload).json()["queued"] == 0
    assert client.post("/api/v1/sites/resume-partial", json={**filters, "site_ids": []}).status_code == 422

    unfiltered = client.post("/api/v1/sites/resume-partial")
    assert {run["site_id"] for run in unfiltered.json()["runs"]} == {added, changed, wrong_category, wrong_coverage}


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

    # Newly added scopes require their own verification before any dispatch.
    with db_session() as db:
        assert db.get(Site, site_id).needs_coverage_check
        assert db.query(SiteScope).filter_by(site_id=site_id, scope_key="secondary").one().pages_scanned == 0
    verified = verify_and_save_script(site_id, script_code=SCOPE_PAGINATED_SCRIPT, strategy_summary="include secondary")
    assert verified["activated"] and set(verified["report"]["allowed_scope_keys"]) == {"default", "secondary"}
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

