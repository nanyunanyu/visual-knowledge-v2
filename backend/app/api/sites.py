"""Sites, scopes, script adapters, and source import API routes."""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, File, Query, UploadFile
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from ..collection import preparation, runner, verifier
from ..db import db_session
from ..db.models import Site, SiteAdapter
from ..errors import BusinessError
from ..sites import adapters, imports, service
from ..storage import get_storage

router = APIRouter(prefix="/api/v1")


class DryRunInput(BaseModel):
    script_code: str = Field(min_length=1, max_length=250_000)
    entry_url: str = ""
    scope_key: str = "default"
    cursor: str = ""
    save_if_passed: bool = False
    manifest: dict = Field(default_factory=dict)
    strategy_summary: str = "在线调试脚本"


@router.get("/sites")
def list_sites(
    q: str = "",
    category: str = "",
    discipline: str = "",
    status: str = "",
    needs_coverage_check: bool | None = None,
    has_adapter: bool | None = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    return service.list_sites(
        q=q,
        category=category,
        discipline=discipline,
        status=status,
        needs_coverage_check=needs_coverage_check,
        has_adapter=has_adapter,
        limit=limit,
        offset=offset,
    )


@router.post("/sites", status_code=201)
def create_site(payload: service.SiteCreateInput):
    return service.create_site(payload)


@router.get("/sites/{site_id}")
def get_site(site_id: str):
    return service.get_site_detail(site_id)


@router.patch("/sites/{site_id}")
def patch_site(site_id: str, payload: service.SitePatchInput):
    return service.patch_site(site_id, payload)


@router.delete("/sites/{site_id}")
def delete_site(site_id: str):
    return service.delete_site(site_id)


@router.post("/sites/{site_id}/credentials")
def save_credentials(site_id: str, payload: service.SiteCredentialsInput):
    return service.save_credentials(site_id, payload)


@router.post("/sites/{site_id}/scopes", status_code=201)
def add_scope(site_id: str, payload: service.ScopeCreateInput):
    return service.add_scope(site_id, payload)


@router.patch("/sites/{site_id}/scopes/{scope_id}")
def patch_scope(site_id: str, scope_id: str, payload: service.ScopePatchInput):
    return service.patch_scope(site_id, scope_id, payload)


@router.delete("/sites/{site_id}/scopes/{scope_id}")
def delete_scope(site_id: str, scope_id: str):
    return service.delete_scope(site_id, scope_id)


@router.post("/sites/{site_id}/adapters/draft", status_code=201)
def save_adapter_draft(site_id: str, payload: adapters.AdapterDraftInput):
    return adapters.save_manual_draft(site_id, payload)


@router.post("/sites/{site_id}/adapters/dry-run")
def dry_run_script(site_id: str, payload: DryRunInput):
    if payload.save_if_passed:
        candidate = adapters.save_adapter_version(site_id, script_code=payload.script_code, strategy_summary=payload.strategy_summary, origin="manual_edited", manifest=payload.manifest)
        return JSONResponse(status_code=202, content={**runner.queue_adapter_verification(site_id, candidate["id"], activate_on_pass=True), "adapter_id": candidate["id"], "version": candidate["version"], "verification_status": "draft", "report": None, "activated": False})
    return {
        "report": verifier.dry_run_verify_script(
            site_id,
            script_code=payload.script_code,
            entry_url=payload.entry_url or None,
            scope_key=payload.scope_key,
            manifest=payload.manifest,
            cursor=payload.cursor,
        )
    }


@router.get("/sites/{site_id}/adapters/{adapter_id}/samples/{index}")
def sample_preview(site_id: str, adapter_id: str, index: int):
    with db_session() as db:
        adapter = db.get(SiteAdapter, adapter_id)
        samples = (adapter.verification_report_json or {}).get("sample_checks", []) if adapter and adapter.site_id == site_id else []
        if not 0 <= index < len(samples) or not samples[index].get("preview_key"):
            raise BusinessError(404, "没有可用的样图预览")
        sample = samples[index]
    try:
        blob = get_storage(sample.get("preview_backend")).read_bytes(sample["preview_key"])
    except FileNotFoundError as exc:
        raise BusinessError(404, "样图预览缺失") from exc
    return Response(blob, media_type="image/jpeg", headers={"Cache-Control": "private, no-cache"})


@router.post("/sites/{site_id}/adapters/{adapter_id}/activate")
def activate_adapter(site_id: str, adapter_id: str):
    return adapters.activate_adapter(site_id, adapter_id)


@router.patch("/sites/{site_id}/adapters/{adapter_id}")
def toggle_adapter(site_id: str, adapter_id: str, payload: adapters.AdapterToggleInput):
    return adapters.toggle_adapter(site_id, adapter_id, payload)


@router.post("/sites/bulk")
def bulk_action(payload: service.SiteBulkActionInput):
    results = {"updated": 0, "queued": [], "skipped": []}
    for sid in dict.fromkeys(payload.site_ids):
        if payload.action in {"enable_ai", "disable_ai", "enable_schedule", "disable_schedule", "set_policy"}:
            patch = service.SitePatchInput()
            if payload.action == "enable_ai":
                patch.auto_process_ai = True
            elif payload.action == "disable_ai":
                patch.auto_process_ai = False
            elif payload.action == "enable_schedule":
                patch.schedule_enabled = True
            elif payload.action == "disable_schedule":
                patch.schedule_enabled = False
            elif payload.action == "set_policy":
                if not payload.access_policy:
                    raise BusinessError(422, "请指定采集策略")
                patch.access_policy = payload.access_policy
            try:
                service.patch_site(sid, patch)
                results["updated"] += 1
            except BusinessError as exc:
                results["skipped"].append({"site_id": sid, "reason": exc.detail})
        elif payload.action == "queue_collect":
            try:
                res = runner.queue_site_collection(sid, trigger_kind="resume", target_images=payload.target_images)
                results["queued"].append(res)
            except Exception as exc:
                results["skipped"].append({"site_id": sid, "reason": getattr(exc, "detail", str(exc))})
        elif payload.action == "queue_map_and_author":
            try:
                res = runner.queue_site_authoring(sid, allow_access_retry=False)
                results["queued"].append(res)
            except Exception as exc:
                results["skipped"].append({"site_id": sid, "reason": getattr(exc, "detail", str(exc))})
    return results


@router.post("/sites/imports", status_code=202)
async def upload_source_files(files: Annotated[list[UploadFile], File()]):
    if not 1 <= len(files) <= imports.MAX_FILES:
        raise BusinessError(422, f"一次请选择 1–{imports.MAX_FILES} 个文件")
    accepted, rejected = [], []
    for f in files:
        try:
            fname, kind = imports.file_info(f.filename)
            data = await f.read(imports.MAX_BYTES + 1)
            if not data:
                raise BusinessError(400, "文件为空")
            if len(data) > imports.MAX_BYTES:
                raise BusinessError(413, "文件超过 20 MiB")
            accepted.append((fname, kind, data))
        except BusinessError as exc:
            rejected.append({"filename": (f.filename or "未命名")[-255:], "reason": exc.detail})
        finally:
            await f.close()
    items = await run_in_threadpool(imports.queue_files, accepted) if accepted else []
    return {"items": items, "rejected": rejected}


@router.post("/sites/imports/text", status_code=202)
def paste_urls(payload: imports.PastedImport):
    return imports.queue_pasted_text(payload)


@router.get("/sites/imports/list")
def list_imports(limit: int = 25, offset: int = 0):
    return imports.list_imports(limit=limit, offset=offset)


@router.get("/sites/imports/{import_id}")
def get_import(import_id: str, status: str = "", limit: int = 50, offset: int = 0):
    return imports.import_detail(import_id, status=status, limit=limit, offset=offset)


@router.patch("/sites/imports/{import_id}/rows/{ordinal}")
def correct_import_row(import_id: str, ordinal: int, payload: imports.CorrectSource):
    return imports.correct_row(import_id, ordinal, payload)


class VerifyAdapterInput(BaseModel):
    activate_on_pass: bool = False


@router.post("/sites/{site_id}/adapters/{adapter_id}/verify", status_code=202)
def verify_adapter(site_id: str, adapter_id: str, payload: VerifyAdapterInput | None = None):
    return runner.queue_adapter_verification(site_id, adapter_id, activate_on_pass=bool(payload and payload.activate_on_pass))


@router.get("/sites/{site_id}/preparation-reports")
def list_preparation_reports(site_id: str):
    return preparation.list_reports(site_id)


@router.get("/sites/{site_id}/preparation-reports/{report_id}")
def get_preparation_report(site_id: str, report_id: str):
    return preparation.get_report(site_id, report_id)
