"""Behavioral coverage for receipts, strict activation and representative verification."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config, jobs
from app.collection import mapper, preparation, sandbox_client, verifier
from app.db import db_session
from app.db.models import AppSetting, PreparationReport, Site, SiteAdapter, SiteScope
from app.errors import BusinessError
from app.llm import agent, client as llm_client
from app.main import app
from app.sites.adapters import (
    AdapterDraftInput,
    activate_adapter,
    save_adapter_version,
    save_manual_draft,
)
from app.sites.service import ScopeCreateInput, SiteCreateInput, add_scope, create_site
from tests.test_script_verification import (
    GOOD_PAGINATED_SCRIPT,
    STALLED_CURSOR_SCRIPT,
    mock_gallery_server,
)


def site_at(base: str, suffix: str = "") -> dict:
    return create_site(
        SiteCreateInput(
            name="Verification atlas", entry_url=f"{base}/api/items?page=1{suffix}"
        )
    )


def test_sandbox_reports_completion_truncation_and_missing_done(isolated_env):
    code = """
def collect(ctx):
    for i in range(20):
        yield {"event": "item", "stable_id": str(i), "image_url": "https://example.org/a.png"}
    yield {"event": "done", "next_cursor": "", "exhausted": True}
"""
    full = sandbox_client.run_script(
        code, entry_url="https://example.org", max_items=0, hard_item_limit=1000
    )
    assert (
        full["completion"] == "complete" and full["item_count"] == 20 and full["done"]
    )
    cut = sandbox_client.run_script(code, entry_url="https://example.org", max_items=15)
    assert cut["completion"] == "truncated" and cut["done"] is None
    missing = sandbox_client.run_script(
        code[: code.index('    yield {"event": "done"')],
        entry_url="https://example.org",
        max_items=0,
    )
    assert missing["completion"] == "missing_done"
    errored = sandbox_client.run_script(
        code[: code.index('    yield {"event": "done"')]
        + '    raise RuntimeError("broken")\n',
        entry_url="https://example.org",
        max_items=0,
    )
    assert errored["completion"] == "error" and errored["item_count"] == 20


def test_single_page_requires_source_terminal_evidence(
    isolated_env, mock_gallery_server
):
    site = site_at(mock_gallery_server)
    single = GOOD_PAGINATED_SCRIPT.replace("else 1", "else 2")
    report = verifier.dry_run_verify_script(
        site["id"],
        script_code=single,
        entry_url=f"{mock_gallery_server}/api/items?page=2",
    )
    assert report["verification_status"] == "verified"
    false_end = STALLED_CURSOR_SCRIPT.replace(
        '"next_cursor": "2", "exhausted": False', '"next_cursor": "", "exhausted": True'
    )
    bad = verifier.dry_run_verify_script(site["id"], script_code=false_end)
    assert bad["verification_status"] != "verified"
    assert "exhausted=True" in bad["cursor_resume_check"]["reason"]


def test_failed_candidate_preserves_active_and_reports_missing_scope(
    isolated_env, mock_gallery_server
):
    site = site_at(mock_gallery_server)
    good = verifier.verify_and_save_script(
        site["id"], script_code=GOOD_PAGINATED_SCRIPT, strategy_summary="good"
    )
    add_scope(
        site["id"],
        ScopeCreateInput(
            scope_key="second",
            label="Second",
            entry_url=f"{mock_gallery_server}/api/items?page=2",
        ),
    )
    bad = verifier.verify_and_save_script(
        site["id"],
        script_code=GOOD_PAGINATED_SCRIPT,
        strategy_summary="wrong for second scope",
    )
    assert bad["verification_status"] != "verified" and not bad["activated"]
    assert len(bad["report"]["scope_results"]) == 2
    assert bad["report"]["scope_results"][0]["passed"]
    assert not bad["report"]["scope_results"][1]["passed"]
    with db_session() as db:
        s = db.get(Site, site["id"])
        assert s.active_adapter_id == good["adapter_id"] and s.needs_coverage_check
        assert db.get(SiteAdapter, bad["adapter_id"]) is not None
    client = TestClient(app)
    summaries = client.get(f"/api/v1/sites/{site['id']}/preparation-reports").json()[
        "items"
    ]
    detail = client.get(
        f"/api/v1/sites/{site['id']}/preparation-reports/{summaries[0]['id']}"
    ).json()
    assert (
        detail["status"] == "candidate" and detail["verification"]["total_scopes"] == 2
    )
    assert detail["receipts"] and "usage" in detail


def test_new_manual_activation_cannot_bypass_and_changed_targets_invalidate(
    isolated_env, mock_gallery_server
):
    site = site_at(mock_gallery_server)
    with pytest.raises(BusinessError, match="当前完整验收"):
        save_manual_draft(
            site["id"],
            AdapterDraftInput(script_code=GOOD_PAGINATED_SCRIPT, activate=True),
        )
    draft = save_adapter_version(
        site["id"],
        script_code=GOOD_PAGINATED_SCRIPT,
        strategy_summary="not verified",
        verification_status="verified",
    )
    with pytest.raises(BusinessError):
        activate_adapter(site["id"], draft["id"])
    good = verifier.verify_and_save_script(
        site["id"],
        script_code=GOOD_PAGINATED_SCRIPT,
        strategy_summary="verified",
        activate_on_pass=False,
    )
    activate_adapter(site["id"], good["adapter_id"])
    add_scope(
        site["id"],
        ScopeCreateInput(
            scope_key="extra", entry_url=f"{mock_gallery_server}/api/items?page=2"
        ),
    )
    with pytest.raises(BusinessError, match="栏目已变化"):
        activate_adapter(site["id"], good["adapter_id"])


def test_legacy_revalidation_does_not_switch_or_reset_cursors(
    isolated_env, mock_gallery_server
):
    site = site_at(mock_gallery_server)
    old = save_adapter_version(
        site["id"], script_code=STALLED_CURSOR_SCRIPT, strategy_summary="legacy"
    )
    with db_session() as db:
        db.get(SiteAdapter, old["id"]).verification_policy_version = 1
        db.get(Site, site["id"]).active_adapter_id = old["id"]
        sc = db.query(SiteScope).filter_by(site_id=site["id"]).first()
        sc.cursor, sc.pages_scanned = "saved", 7
    client = TestClient(app)
    queued = client.post(f"/api/v1/sites/{site['id']}/adapters/{old['id']}/verify")
    assert queued.status_code == 202
    jobs.execute(queued.json()["job_id"], heartbeat=False)
    with db_session() as db:
        assert db.get(Site, site["id"]).active_adapter_id == old["id"]
        assert db.get(SiteAdapter, old["id"]).verification_status == "suspect"
        sc = db.query(SiteScope).filter_by(site_id=site["id"]).first()
        assert (sc.cursor, sc.pages_scanned) == ("saved", 7)


def test_receipt_forgery_and_early_ai_final_are_rejected(
    isolated_env, mock_gallery_server, monkeypatch, pi_transcript
):
    site = site_at(mock_gallery_server)
    monkeypatch.setenv("AGENT_API_KEY", "test-key")
    monkeypatch.setenv("AGENT_SUB_MODEL", "test-model")
    monkeypatch.setattr(
        llm_client,
        "responses_request_with_fallback",
        lambda *a, **kw: {
            "output": [
                {
                    "type": "message",
                    "content": [
                        {
                            "type": "output_text",
                            "text": json.dumps(
                                {
                                    "status": "ready",
                                    "evidence_ids": ["forged"],
                                    "script_code": GOOD_PAGINATED_SCRIPT,
                                }
                            ),
                        }
                    ],
                }
            ]
        },
    )

    @preparation.prepared
    def attempt(site_id):
        ctx = preparation.current()
        assert ctx
        with pytest.raises(BusinessError, match="证据编号"):
            ctx.validate_refs(["forged"])
        return agent.run_agent_tool_loop(
            "author",
            schema_name="script_author",
            schema=agent.SCRIPT_AUTHOR_SCHEMA,
            toolbox=agent.ProbeToolbox(
                entry_url=f"{mock_gallery_server}/api/items", stage="authoring"
            ),
            include_test_script=True,
            max_turns=2,
        )

    with pytest.raises(BusinessError, match="未完成有效试跑"):
        attempt(site["id"])
    with db_session() as db:
        report = db.query(PreparationReport).filter_by(site_id=site["id"]).one()
        assert report.status == "failed" and report.data["budget"]["turns"] == 1
        assert report.adapter_id is not None
        assert db.get(Site, site["id"]).active_adapter_id is None


def test_site_mapping_binds_forged_evidence_ids_to_probe_receipts(
    isolated_env, mock_gallery_server, monkeypatch, pi_transcript
):
    site = site_at(mock_gallery_server)
    monkeypatch.setenv("AGENT_API_KEY", "test-key")
    monkeypatch.setenv("AGENT_SUB_MODEL", "test-model")
    calls = iter([
        {
            "output": [{
                "type": "function_call",
                "call_id": "probe",
                "name": "probe_http",
                "arguments": json.dumps({"url": f"{mock_gallery_server}/api/items?page=1"}),
            }]
        },
        {
            "output": [{
                "type": "message",
                "content": [{
                    "type": "output_text",
                    "text": json.dumps({
                        "status": "ready",
                        "evidence_ids": ["forged-top-level"],
                        "site_kind": "rest_api",
                        "estimated_total": 8,
                        "two_hop_detail": False,
                        "description_strategy": None,
                        "strategy_summary": "JSON API 分页采集",
                        "media_hosts": ["127.0.0.1"],
                        "notes": "ok",
                        "scopes": [{
                            "scope_key": "default",
                            "label": "图库",
                            "entry_url": f"{mock_gallery_server}/api/items?page=1",
                            "estimated_items": 8,
                            "structure_key": "json-pages",
                            "evidence_ids": ["forged-scope"],
                            "extraction": {
                                "kind": "json",
                                "items_path": "items",
                                "image_path": "image_url",
                                "detail_path": "",
                                "description_path": "",
                                "next_path": "next_page",
                                "total_path": "",
                                "items_css": "",
                                "image_css": "",
                                "detail_css": "",
                                "description_css": "",
                                "next_css": "",
                                "terminal_css": "",
                            },
                            "probe_request": {
                                "url": f"{mock_gallery_server}/api/items?page=1",
                                "method": "GET",
                                "body": "",
                            },
                        }],
                    }),
                }],
            }]
        },
    ])
    monkeypatch.setattr(
        llm_client, "responses_request_with_fallback", lambda *a, **kw: next(calls)
    )

    result = mapper.map_site(site["id"])
    assert result["status"] == "mapped"
    manifest = result["manifest"]
    assert manifest["evidence_ids"] and "forged-top-level" not in manifest["evidence_ids"]
    assert manifest["scopes"][0]["evidence_ids"]
    assert "forged-scope" not in manifest["scopes"][0]["evidence_ids"]
    with db_session() as db:
        report = db.query(PreparationReport).filter_by(site_id=site["id"]).one()
        receipt_ids = {receipt["id"] for receipt in report.data["receipts"]}
        assert set(manifest["evidence_ids"]).issubset(receipt_ids)
        assert set(manifest["scopes"][0]["evidence_ids"]).issubset(receipt_ids)


def test_script_author_binds_missing_model_evidence_to_real_probe_receipts(
    isolated_env, mock_gallery_server, monkeypatch, pi_transcript
):
    site = site_at(mock_gallery_server)
    monkeypatch.setenv("AGENT_API_KEY", "test-key")
    monkeypatch.setenv("AGENT_SUB_MODEL", "test-model")
    responses = iter([
        {
            "output": [
                {
                    "type": "function_call",
                    "call_id": "probe",
                    "name": "probe_http",
                    "arguments": json.dumps({"url": f"{mock_gallery_server}/api/items?page=1"}),
                },
                {
                    "type": "function_call",
                    "call_id": "trial",
                    "name": "test_collector_script",
                    "arguments": json.dumps({
                        "script_code": GOOD_PAGINATED_SCRIPT,
                        "entry_url": f"{mock_gallery_server}/api/items?page=1",
                    }),
                },
            ]
        },
        {
            "output": [
                {
                    "type": "message",
                    "content": [{
                        "type": "output_text",
                        "text": json.dumps({
                            "status": "ready",
                            "evidence_ids": ["model-omitted-the-real-uuid"],
                            "strategy_summary": "JSON API 分页采集",
                            "script_code": GOOD_PAGINATED_SCRIPT,
                            "media_hosts": ["127.0.0.1"],
                            "notes": "ok",
                        }),
                    }],
                }
            ]
        },
    ])
    monkeypatch.setattr(
        llm_client, "responses_request_with_fallback", lambda *a, **kw: next(responses)
    )

    @preparation.prepared
    def author(site_id):
        return agent.run_agent_tool_loop(
            "author",
            schema_name="script_author",
            schema=agent.SCRIPT_AUTHOR_SCHEMA,
            toolbox=agent.ProbeToolbox(
                entry_url=f"{mock_gallery_server}/api/items?page=1", stage="authoring"
            ),
            include_test_script=True,
            max_turns=2,
            stage="authoring",
        )

    answer = author(site["id"])
    assert answer["status"] == "ready"
    assert len(answer["evidence_ids"]) == 1
    with db_session() as db:
        report = db.query(PreparationReport).filter_by(site_id=site["id"]).one()
        assert answer["evidence_ids"][0] == report.data["receipts"][0]["id"]
        assert report.data["budget"]["trials"] == 1


def test_scope_selection_covers_structures_and_blocks_excess(isolated_env):
    opts = config.collector_options() | {
        "verify_scope_target": 3,
        "verify_scope_limit": 4,
    }
    scopes = [
        {"scope_key": str(i), "family": str(i), "estimated_items": i} for i in range(5)
    ]
    selected, issues = verifier.select_scopes(scopes, opts)
    assert len(selected) == 4 and issues
    selected, issues = verifier.select_scopes(
        scopes[:3] + [{"scope_key": "alias", "family": "0", "estimated_items": 90}],
        opts,
    )
    assert len(selected) == 3 and not issues
    assert {s["family"] for s in selected} == {"0", "1", "2"}


def test_shared_budget_and_timeout_are_durable(isolated_env, mock_gallery_server):
    site = site_at(mock_gallery_server)
    with db_session() as db:
        db.add(AppSetting(key="collector.prepare_probe_limit", value="4"))

    @preparation.prepared
    def task(site_id):
        ctx = preparation.current()
        ctx.phase = "mapping"
        ctx.consume("probes", stage="mapping")
        ctx.consume("probes", stage="mapping")
        with pytest.raises(BusinessError, match="预算"):
            ctx.consume("probes", stage="mapping")
        ctx.phase = "verification"
        ctx.consume("probes", stage="verification")
        ctx.deadline = ctx.started - 1
        ctx.check()

    with pytest.raises(BusinessError) as exc:
        task(site["id"])
    assert exc.value.status_code == 408
    with db_session() as db:
        report = db.query(PreparationReport).filter_by(site_id=site["id"]).one()
        assert report.status == "timeout" and report.data["budget"]["probes"] == 3


def test_report_redacts_response_bodies_and_signed_urls():
    data = preparation.compact(
        {
            "url": "https://example.org/image?token=secret&page=2",
            "cookies": "private",
            "body_preview": "full response",
            "facts": {
                "image_url": "https://u:pass@example.org/a?X-Amz-Signature=secret"
            },
        }
    )
    assert "secret" not in json.dumps(data) and "private" not in json.dumps(data)
    assert "pass@" not in data["facts"][
        "image_url"
    ] and "full response" not in json.dumps(data)


def test_single_automatic_repair_reverifies_new_code(
    isolated_env, mock_gallery_server, monkeypatch
):
    from app.collection import mapper, script_author

    site = site_at(mock_gallery_server)

    def mapped(site_id, **kwargs):
        ctx = preparation.current()
        ctx.manifest = {
            "scopes": [
                {
                    "scope_key": "default",
                    "entry_url": f"{mock_gallery_server}/api/items?page=1",
                    "structure_key": "json",
                    "extraction": {
                        "kind": "json",
                        "items_path": "items",
                        "image_path": "image_url",
                        "next_path": "next_page",
                    },
                }
            ]
        }
        return {"manifest": ctx.manifest, "status": "mapped"}

    codes = iter([STALLED_CURSOR_SCRIPT, GOOD_PAGINATED_SCRIPT])

    def generate(*args, **kwargs):
        preparation.current().consume("turns")
        return {
            "status": "ready",
            "script_code": next(codes),
            "strategy_summary": "repair",
        }

    monkeypatch.setattr(mapper, "map_site", mapped)
    monkeypatch.setattr(agent, "run_agent_tool_loop", generate)
    result = script_author.author_site_script(site["id"])
    assert result["activated"] and result["verification_status"] == "verified"
    with db_session() as db:
        versions = (
            db.query(SiteAdapter)
            .filter_by(site_id=site["id"])
            .order_by(SiteAdapter.version)
            .all()
        )
        assert [v.verification_status for v in versions] == ["suspect", "verified"]
        report = db.query(PreparationReport).filter_by(site_id=site["id"]).one()
        assert report.status == "passed" and report.data["budget"]["repairs"] == 1
        assert report.data["budget"]["turns"] == 2


def test_cancelled_verification_preserves_candidate_and_active(
    isolated_env, mock_gallery_server, monkeypatch
):
    site = site_at(mock_gallery_server)
    active = verifier.verify_and_save_script(
        site["id"], script_code=GOOD_PAGINATED_SCRIPT, strategy_summary="good"
    )
    candidate = save_adapter_version(
        site["id"],
        script_code=GOOD_PAGINATED_SCRIPT + "\n# new",
        strategy_summary="candidate",
    )
    client = TestClient(app)
    queued = client.post(
        f"/api/v1/sites/{site['id']}/adapters/{candidate['id']}/verify",
        json={"activate_on_pass": True},
    ).json()
    original = sandbox_client.run_script

    def cancel_before_result(*args, **kwargs):
        assert client.post(f"/api/v1/jobs/{queued['job_id']}/cancel").status_code == 200
        return original(*args, **kwargs)

    monkeypatch.setattr(sandbox_client, "run_script", cancel_before_result)
    jobs.execute(queued["job_id"], heartbeat=False)
    with db_session() as db:
        assert db.get(Site, site["id"]).active_adapter_id == active["adapter_id"]
        report = db.query(PreparationReport).filter_by(job_id=queued["job_id"]).one()
        assert report.status == "cancelled" and report.adapter_id == candidate["id"]
        assert db.get(SiteAdapter, candidate["id"]).verification_status == "draft"


def test_static_figcaptions_are_matched_per_image():
    from sandbox_runner.evidence import extract

    html = '<html><figure><img src="1.png"><figcaption>first</figcaption></figure><figure><img src="2.png"><figcaption>second</figcaption></figure></html>'
    observed = extract(
        html,
        "https://example.org/atlas",
        {"kind": "html", "items_css": "img", "next_css": 'a[rel="next"]'},
    )
    assert observed["terminal"] and observed["count"] == 2
    assert [(i["image_url"], i["description"]) for i in observed["items"]] == [
        ("https://example.org/1.png", "first"),
        ("https://example.org/2.png", "second"),
    ]
    dynamic = extract(
        html + '<script src="app.js"></script>',
        "https://example.org/atlas",
        {"kind": "html", "items_css": "img", "next_css": 'a[rel="next"]'},
    )
    assert not dynamic["terminal"]


def test_policy_migration_grandfathers_existing_versions(isolated_env):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import text
    from app.db.session import engine

    site = create_site(
        SiteCreateInput(name="Migration", entry_url="https://example.org/gallery")
    )
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.set_main_option(
        "script_location", str(Path(__file__).resolve().parents[1] / "migrations")
    )
    with engine().begin() as conn:
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0008_model_call_logs")
        conn.execute(
            text(
                "INSERT INTO site_adapters (id,site_id,version,origin,script_code,script_sha256,strategy_summary,verification_status,enabled,disabled_reason) VALUES ('legacy',:site,1,'manual_edited','','','','verified',true,'')"
            ),
            {"site": site["id"]},
        )
        conn.execute(
            text("UPDATE sites SET active_adapter_id='legacy' WHERE id=:site"),
            {"site": site["id"]},
        )
        command.upgrade(cfg, "head")
    new = save_adapter_version(
        site["id"], script_code=GOOD_PAGINATED_SCRIPT, strategy_summary="new"
    )
    with db_session() as db:
        assert db.get(SiteAdapter, "legacy").verification_policy_version == 1
        assert db.get(Site, site["id"]).active_adapter_id == "legacy"
        assert db.get(SiteAdapter, new["id"]).verification_policy_version == 2
