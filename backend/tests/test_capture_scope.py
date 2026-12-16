"""V3 collector provenance, source identity, activation and recovery."""
import json

import pytest
from fastapi.testclient import TestClient

from app import jobs
from app.collection import preparation, runner, sandbox_client, verifier
from app.db import db_session
from app.db.models import PreparationReport, Site, SiteAdapter, SiteScope
from app.errors import BusinessError
from app.llm.agent import ProbeToolbox
from app.main import app
from app.sites.service import ScopeCreateInput, add_scope
from app.sites.url_utils import url_key
from app.storage.local import bucket_key
from sandbox_runner.capture import svg_size
from sandbox_runner.evidence import extract
from tests.test_collector_preparation import site_at
from tests.test_script_verification import GOOD_PAGINATED_SCRIPT, mock_gallery_server

SVG = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 200"><path d="M0 0 L40 100"/></svg>'


@pytest.mark.parametrize("node", [
    b"<script>bad()</script>", b'<image href="https://invalid.example/a"/>',
    b'<animate attributeName="x"/>', b'<g onclick="bad()"/>', b'<use href="file:///fake"/>',
    b'<style>@import "foo";</style>', b'<foreignObject/>', b'<style>rect {fill:url(https://invalid.example/x)}</style>',
])
def test_static_svg_does_not_load_external_or_active_content(node):
    assert svg_size(SVG) == (2048, 1024)
    with pytest.raises(ValueError):
        svg_size(SVG.replace(b"</svg>", node + b"</svg>"))
    assert bucket_key("abcdef", "svg").endswith(".svg")


def test_json_templates_and_missing_record_accounting():
    rows = [{"id": "A/B", "drawing": {"molfile": "structure"}, "name": "A"}, {"id": "B", "drawing": None}]
    rules = {"kind": "json", "items_path": "rows", "id_path": "id", "required_path": "drawing",
             "image_template": "/image/{id}.svg", "detail_template": "/detail/{id}",
             "description_path": "name", "next_path": "next"}
    data = json.dumps({"rows": rows, "next": None})
    facts = extract(data, "https://example.org/list", rules)
    assert facts["count"] == facts["skipped_missing"] == 1 and facts["terminal"]
    assert facts["items"][0] == {"record_id": "A/B", "description": "A",
                                 "image_url": "https://example.org/image/A%2FB.svg",
                                 "page_url": "https://example.org/detail/A%2FB"}
    for template in ("https://elsewhere.example/{id}", "/{id.x}", "/{id}/{id}"):
        assert "error" in extract(data, "https://example.org/list", {**rules, "image_template": template})


def test_distinct_browser_elements_and_rejection_of_untrusted_files():
    facts = extract("<canvas></canvas><canvas></canvas>", "https://example.org/chart",
                    {"kind": "html", "items_css": "canvas", "capture_method": "element_screenshot"})
    assert len({url_key(i["image_url"]) for i in facts["items"]}) == 2
    with pytest.raises(ValueError, match="独立核查"):
        sandbox_client.prepare_media({"artifact_b64": "x"}, b"x", "image/png", limit=100)


def test_partial_activation_enforces_scope_and_protects_previous(isolated_env, mock_gallery_server):
    sid = site_at(mock_gallery_server)["id"]
    other = add_scope(sid, ScopeCreateInput(scope_key="other", label="Other",
                                           entry_url=mock_gallery_server + "/api/items?page=2"))
    result = verifier.verify_and_save_script(sid, script_code=GOOD_PAGINATED_SCRIPT, strategy_summary="one")
    assert result["verification_status"] == "partial" and result["activated"]
    assert result["report"]["allowed_scope_keys"] == ["default"]
    with pytest.raises(BusinessError, match="尚未验收"):
        runner.queue_site_collection(sid, scope_ids=[other["id"]])
    job = runner.queue_site_collection(sid)
    jobs.execute(job["job_id"], heartbeat=False)
    with db_session() as db:
        assert db.get(SiteScope, other["id"]).pages_scanned == 0
        site = db.get(Site, sid)
        assert site.needs_coverage_check and site.collection_status == "partial"
        assert site.ingested_count > 0
    assert sid not in runner.preview_partial_sites(runner.ResumePartialFilters())


def test_trials_durable_across_interruption_and_resume(isolated_env, mock_gallery_server):
    sid = site_at(mock_gallery_server)["id"]
    url = mock_gallery_server + "/api/items?page=1"

    @preparation.prepared
    def interrupt(site_id):
        box = ProbeToolbox(entry_url=url, stage="authoring")
        probe = box.call("probe_http", {"url": url})
        assert box.call("probe_http", {"url": url})["evidence_id"] == probe["evidence_id"]
        for _ in range(2):
            trial = box.call("test_collector_script", {"entry_url": url, "script_code": GOOD_PAGINATED_SCRIPT})
            assert trial["valid_sample_count"] > 0
        raise BusinessError(408, "timeout")

    with pytest.raises(BusinessError):
        interrupt(sid)
    with db_session() as db:
        rep = db.query(PreparationReport).filter_by(site_id=sid).one()
        assert rep.data["budget"]["probes"] == 1 and len(rep.data["trial_results"]) == 2
        assert rep.status == "timeout" and rep.adapter_id
        assert db.query(SiteAdapter).filter_by(site_id=sid).count() == 1
        assert db.get(Site, sid).active_adapter_id is None
    fresh = preparation.Preparation(sid)
    fresh.resume(rep.id)
    assert fresh.resume_hint["code"].strip() == GOOD_PAGINATED_SCRIPT.strip()
    assert not fresh.receipts
    wrong = site_at(mock_gallery_server, "&other=yes")["id"]
    with pytest.raises(BusinessError):
        preparation.Preparation(wrong).resume(rep.id)
    client = TestClient(app)
    assert client.get(f"/api/v1/sites/{sid}").status_code == 200


def test_svg_original_download_is_attachment_and_png_stays_primary(isolated_env, mock_gallery_server):
    from app.assets.quality import inspect_image
    from app.collection.ingest import ingest_item_bytes
    from app.db.models import CollectionRun
    from tests.conftest import make_textured_png
    site = site_at(mock_gallery_server)
    with db_session() as db:
        sc = db.query(SiteScope).filter_by(site_id=site["id"]).one()
        db.add(CollectionRun(id="svg-run", site_id=site["id"], trigger_kind="manual", status="running"))
    png = make_textured_png()
    url = mock_gallery_server + "/image/a.svg"
    status, aid = ingest_item_bytes(
        site_id=site["id"], scope_id=sc.id, run_id="svg-run", adapter_version=1,
        item={"image_url": url}, resolved_url=url, blob=png, check=inspect_image(png),
        site_name="SVG test", site_license="", target_context={}, auto_process_ai=False,
        seen_keys={url}, capture={"capture_method": "svg"}, original_svg=SVG)
    assert status == "collected"
    client = TestClient(app)
    path = f"/api/v1/assets/{aid}"
    assert client.get(path + "/image").content == png
    original = client.get(path + "/original")
    assert original.content == SVG and original.headers["Content-Disposition"].startswith("attachment")
    assert client.get(path).json()["capture"]["original_mime_type"] == "image/svg+xml"


def test_sample_thumbnail_scoped_to_site(isolated_env, mock_gallery_server):
    sid = site_at(mock_gallery_server)["id"]
    result = verifier.verify_and_save_script(sid, script_code=GOOD_PAGINATED_SCRIPT, strategy_summary="trial")
    client = TestClient(app)
    url = f"/api/v1/sites/{sid}/adapters/{result['adapter_id']}/samples/0"
    assert client.get(url).content.startswith(b"\xff\xd8")
    assert client.get(url.replace(sid, "other-site")).status_code == 404
