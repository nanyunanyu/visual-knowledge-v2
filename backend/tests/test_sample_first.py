"""Sample-first preparation, durable recovery and conditional transfer to collection."""

import pytest
from app import jobs
from app.collection import (
    coverage,
    mapper,
    preparation,
    runner,
    sandbox_client,
    script_author,
    verifier,
)
from app.db import db_session
from app.db.models import CollectionRun, Job, PreparationReport, Site, SiteAdapter
from app.errors import BusinessError
from app.llm import agent
from app.main import app
from app.sites.service import SiteCreateInput, create_site
from fastapi.testclient import TestClient

ROOT = "https://book.example.org/"
CODE = """def collect(ctx):
    yield {'event': 'done', 'exhausted': True, 'next_cursor': ''}
def discover_scopes(ctx):
    return []
"""
RULES = {"kind": "html", "items_css": "figure", "image_css": "img", "next_css": "a.next"}


@pytest.fixture()
def book(isolated_env, monkeypatch):
    sid = create_site(SiteCreateInput(name="book", entry_url=ROOT))["id"]

    def probe(url, **kw):
        return {
            "status": 200,
            "final_url": url,
            "extracted": {"items": [{"image_url": ROOT + "a.jpg"}] if kw.get("extraction") else []},
        }

    monkeypatch.setattr(sandbox_client, "probe_http", probe)
    monkeypatch.setattr(sandbox_client, "validate_script", lambda code: None)
    return sid


def chapter(n):
    return {"scope_key": f"chapter-{n}", "entry_url": ROOT + str(n), "label": str(n)}


def test_sample_short_circuit_and_no_progress(book, monkeypatch):
    def mapping(*a, toolbox, **kw):
        p = toolbox.call("probe_http", {"url": ROOT + "1", "extraction": RULES})
        assert p["probes_remaining"] == 0
        assert "error" in toolbox.call("probe_http", {"url": ROOT + "2"})
        return {
            "status": "incomplete",
            "scopes": [
                chapter(1) | {"extraction": RULES, "evidence_ids": [p["evidence_id"]]},
                *[chapter(i) for i in range(2, 23)],
            ],
        }

    monkeypatch.setattr(agent, "run_agent_tool_loop", mapping)
    result = mapper.map_site(book)
    assert result["status"] == "mapped" and len(result["manifest"]["scopes"]) == 1
    with db_session() as db:
        r = db.get(PreparationReport, result["preparation_report_id"])
        assert r.data["budget"]["probes"] == 2 and len(r.resume_snapshot["pending_scopes"]) == 21
    box = agent.ProbeToolbox(entry_url=ROOT, stage="mapping")
    for i in range(4):
        box.call("probe_http", {"url": ROOT + str(i)})
    assert "error" in box.call("probe_http", {"url": ROOT + "4"})


def test_legacy_tail_and_untruncated_snapshot(book, monkeypatch):
    ctx = preparation.Preparation(book)
    ctx.manifest = {"scopes": [chapter(i) for i in range(350)] + [chapter(400) | {"extraction": RULES}]}
    ctx.status = "failed"
    ctx.persist()
    with db_session() as db:
        report = db.get(PreparationReport, ctx.id)
        assert len(report.resume_snapshot["manifest"]["scopes"]) == 351
        report.data = {**report.data, "manifest": ctx.manifest}
        report.resume_snapshot = {}

    @preparation.prepared
    def resume(site_id):
        current = preparation.current()
        current.resume(automatic=True)
        assert current.resume_report_id == ctx.id and not current.receipts
        assert current.remaining_probes("mapping") == 80
        return mapper.map_site(site_id)

    result = resume(book)
    assert result["manifest"]["scopes"][0]["scope_key"] == "chapter-400"
    assert (
        TestClient(app)
        .post(f"/api/v1/sites/{book}/author", json={"resume_report_id": ctx.id, "fresh_start": True})
        .status_code
        == 422
    )


@pytest.mark.parametrize("handoff", [False, True])
def test_batches_and_single_handoff(book, monkeypatch, handoff):
    verified = []

    def mapped(*a, **kw):
        return {"status": "mapped", "manifest": {"scopes": [chapter(1) | {"extraction": RULES}]}}

    def run(*a, **kw):
        return {"ok": True, "scopes": [chapter(i) for i in range(1, 23)] + [chapter(2)]}

    def verify(sid, code, sc, *a, **kw):
        key = sc["scope_key"]
        verified.append(key)
        if handoff and len(verified) == 2:
            for _ in range(2):
                runner.collect_after(book, job_id, runner.CollectSiteInput(max_pages=7))
        return {"scope_key": key, "entry_url": sc["entry_url"], "passed": True, "issues": [], "evidence_id": key}

    monkeypatch.setattr(mapper, "map_site", mapped)
    monkeypatch.setattr(sandbox_client, "run_script", run)
    monkeypatch.setattr(verifier, "_verify_scope", verify)
    monkeypatch.setattr(agent, "run_agent_tool_loop", lambda *a, **kw: {"status": "ready", "script_code": CODE})
    job_id = runner.queue_site_authoring(book)["job_id"]
    jobs.execute(job_id, heartbeat=False)
    job = jobs.get(job_id)
    assert job["status"] == "completed", job
    assert len(verified) == (2 if handoff else 22), job["result"]["stop_reason"]
    with db_session() as db:
        ad = db.get(SiteAdapter, db.get(Site, book).active_adapter_id)
        assert set(ad.verified_scopes) == set(verified)
        assert db.query(CollectionRun).count() == int(handoff)
        if handoff:
            successor = db.query(Job).filter_by(kind="site_collect").one()
            assert successor.payload["max_pages"] == 7 and len(successor.payload["scope_ids"]) == 2
        assert db.query(PreparationReport).one().data["batch"] == (1 if handoff else 3)


def test_group_failures_and_reject_stale_handoff(book):
    issues = [{"passed": False, **chapter(i), "issues": [f"缺少 {i} 个条目"]} for i in range(5)]
    issues.append({"passed": False, **chapter(6), "issues": ["HTTP 429"]})
    assert len(coverage.repair_examples({"scope_results": issues})) == 1
    jid = runner.queue_site_authoring(book)["job_id"]
    with pytest.raises(BusinessError):
        runner.collect_after(book, jid, runner.CollectSiteInput())


def test_terminal_refinement_requires_original_items_and_captions(book):
    @preparation.prepared
    def check(site_id):
        ctx = preparation.current()
        ctx.phase = "authoring"
        box = agent.ProbeToolbox(entry_url=ROOT, stage="authoring")

        def probe(items):
            result = {"status": 200, "extracted": {"items": items, "terminal": True}}
            result["evidence_id"] = ctx.receipt("probe_http", ROOT, result, "authoring")
            return result

        original = {"image_url": ROOT + "a.jpg", "description": "art"}
        new = {"image_url": ROOT + "b.jpg"}
        ref = probe([original])["evidence_id"]
        sc = {"entry_url": ROOT, "extraction": RULES, "evidence_ids": [ref]}
        ctx.manifest = {"scopes": [sc]}
        rules = RULES | {"terminal_css": ".article-end", "items_css": "article figure"}
        box._record_terminal_rule(ROOT, rules, probe([new]))
        box._record_terminal_rule(ROOT, rules, probe([new, original | {"description": ""}]))
        assert sc["extraction"] == RULES
        box._record_terminal_rule(ROOT, rules, probe([original, new]))
        assert sc["extraction"] == rules
        return {}

    check(book)


def test_resume_partial_skips_passed_scopes_and_handles_budget(book, monkeypatch):
    calls = []

    def verify(sid, code, sc, *a, **kw):
        calls.append(sc["scope_key"])
        return {"scope_key": sc["scope_key"], "entry_url": sc["entry_url"], "passed": True, "issues": []}

    monkeypatch.setattr(verifier, "_verify_scope", verify)
    monkeypatch.setattr(
        sandbox_client, "run_script", lambda *a, **kw: {"ok": True, "scopes": [chapter(i) for i in range(1, 5)]}
    )

    @preparation.prepared
    def partial(site_id):
        ctx = preparation.current()
        manifest = {"scopes": [chapter(1) | {"extraction": RULES}]}
        result = verifier.verify_and_save_script(
            site_id, script_code=CODE, strategy_summary="first", manifest=manifest, origin="agent_generated"
        )
        ctx.options["verify_scope_target"] = 1

        def pause(sid, code, sc, *a, **kw):
            ctx.counts["probes"] = ctx.options["prepare_probe_limit"]
            return verify(sid, code, sc, *a, **kw)

        monkeypatch.setattr(verifier, "_verify_scope", pause)
        return coverage.extend(ctx, result, CODE, "first", None)

    result = partial(book)
    assert result["activated"] and len(calls) == 2
    monkeypatch.setattr(verifier, "_verify_scope", verify)
    monkeypatch.setattr(agent, "run_agent_tool_loop", lambda *a, **kw: pytest.fail("unneeded model call"))
    resumed = script_author.author_site_script(book)
    assert resumed["adapter_id"] == result["adapter_id"]
    assert len(set(calls)) == len(calls) == 4
    assert len(resumed["report"]["allowed_scope_keys"]) == 4


def test_incomplete_author_uses_exact_passing_code(book, monkeypatch):
    from app.llm import pi_runner

    class Stub:
        def __init__(self, **kw):
            self.toolbox = kw["toolbox"]

        def run(self, *args, **kwargs):
            self.toolbox.call("test_collector_script", {"script_code": CODE})
            return {"status": "incomplete", "script_code": CODE + "\n# untested"}

        def close(self):
            pass

    monkeypatch.setattr(pi_runner, "PiTaskClient", Stub)
    monkeypatch.setattr(
        sandbox_client,
        "run_script",
        lambda *a, **kw: {"completion": "complete", "trial_checks": [{"valid": True}]},
    )

    @preparation.prepared
    def author(site_id):
        ctx = preparation.current()
        ref = ctx.receipt("probe_http", ROOT, {"status": 200}, "mapping")
        ctx.manifest = {"evidence_ids": [ref]}
        answer = agent.run_agent_tool_loop(
            "author",
            schema_name="script_author",
            schema=agent.SCRIPT_AUTHOR_SCHEMA,
            toolbox=agent.ProbeToolbox(entry_url=ROOT, stage="authoring"),
            include_test_script=True,
            stage="authoring",
        )
        assert answer["script_code"] == CODE
        assert answer["evidence_ids"] == [ref]
        with db_session() as db:
            assert not db.get(Site, site_id).active_adapter_id
        return answer

    author(book)


def test_no_handoff_after_cancel(book):
    job_id = runner.queue_site_authoring(book)["job_id"]
    claimed = jobs.repository.claim(job_id)
    with db_session() as db:
        row = db.get(Job, job_id)
        row.payload = {"collect_after": {"adapter_id": "old", "options": {}}}
        jobs.cancel(db, job_id, running=True)
    jobs.repository.finish(claimed, status="completed", result={})
    with db_session() as db:
        assert db.get(Job, job_id).status == "cancelled"
        assert not db.query(CollectionRun).count()


def test_plain_raster_fragment_preserves_query_and_element_identity():
    url = ROOT + "image.jpe?revision=1"
    assert verifier._image_resource(url+"#fixme") == url
    assert verifier._image_resource(url+"#element-0") == url+"#element-0"
    assert verifier._image_resource(ROOT+"sprite.svg#one") == ROOT+"sprite.svg#one"
    assert verifier._image_resource(url) != verifier._image_resource(ROOT+"image.jpe?revision=2")
