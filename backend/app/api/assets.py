"""Assets query, image serving, manual review, and AI processing routes."""
from __future__ import annotations

import hmac
from typing import Literal

from fastapi import APIRouter, File, Form, Header, Query, Response, UploadFile
from starlette.concurrency import run_in_threadpool

from .. import config, constants
from ..assets import service as assets_svc
from ..errors import BusinessError
from ..vision import service as vision_svc

router = APIRouter(prefix="/api/v1")


def _filters(
    site_id: str = "",
    delivery_batch_id: str = "",
    discipline: str = "",
    subfield: str = "",
    quality: str = "",
    review_status: str = "",
    ai_stage_state: str = "",
    audit_status: str = "",
    q: str = "",
) -> assets_svc.AssetFilters:
    return assets_svc.AssetFilters(
        site_id=site_id,
        delivery_batch_id=delivery_batch_id,
        discipline=discipline,
        subfield=subfield,
        quality=quality,
        review_status=review_status,
        ai_stage_state=ai_stage_state,
        audit_status=audit_status,
        q=q,
    )


@router.get("/assets")
def list_assets(
    site_id: str = "",
    delivery_batch_id: str = "",
    discipline: str = "",
    subfield: str = "",
    quality: str = "",
    review_status: str = "",
    ai_stage_state: str = "",
    audit_status: str = "",
    q: str = "",
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    return assets_svc.list_assets(
        _filters(site_id, delivery_batch_id, discipline, subfield, quality, review_status, ai_stage_state, audit_status, q),
        limit=limit,
        offset=offset,
    )


@router.get("/assets/{asset_id}")
def get_asset(asset_id: str):
    return assets_svc.get_asset_detail(asset_id)


@router.get("/assets/{asset_id}/adjacent")
def adjacent_asset(
    asset_id: str,
    site_id: str = "",
    delivery_batch_id: str = "",
    discipline: str = "",
    subfield: str = "",
    quality: str = "",
    review_status: str = "",
    ai_stage_state: str = "",
    audit_status: str = "",
    q: str = "",
):
    return assets_svc.adjacent_asset(
        asset_id,
        _filters(site_id, delivery_batch_id, discipline, subfield, quality, review_status, ai_stage_state, audit_status, q),
    )


@router.get("/assets/{asset_id}/original")
def get_original(asset_id: str):
    return Response(content=assets_svc.get_svg_original(asset_id), media_type="application/octet-stream",
                    headers={"Content-Disposition": 'attachment; filename="original.svg"',
                             "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox; default-src 'none'"})


@router.get("/assets/{asset_id}/image")
def get_asset_image(asset_id: str):
    blob, mime, fname = assets_svc.get_asset_image_bytes(asset_id)
    return Response(content=blob, media_type=mime, headers={"Cache-Control": "private, max-age=86400", "Content-Disposition": f'inline; filename="{fname}"'})


@router.patch("/assets/{asset_id}")
def edit_asset(asset_id: str, payload: assets_svc.AssetEditInput):
    return assets_svc.edit_annotation(asset_id, payload)


@router.patch("/assets/{asset_id}/metadata")
def update_asset_metadata(asset_id: str, payload: assets_svc.AssetMetadataInput):
    return assets_svc.update_asset_metadata(asset_id, payload)


@router.post("/assets/{asset_id}/review")
def review_asset(
    asset_id: str,
    payload: assets_svc.AssetReviewInput,
    x_forwarded_user: str | None = Header(default=None),
):
    return assets_svc.review_asset(asset_id, payload, default_reviewer=(x_forwarded_user or "").strip())


@router.post("/assets/assign-batch")
def assign_delivery_batch(payload: assets_svc.AssignDeliveryInput):
    return assets_svc.assign_delivery_batch(payload)


@router.post("/assets/{asset_id}/ai", status_code=202)
def trigger_asset_ai(asset_id: str, mode: Literal["pipeline", "generate", "audit"] = "pipeline"):
    return vision_svc.submit_single_asset_ai(asset_id, mode=mode)


@router.post("/assets/ai/bulk", status_code=202)
def trigger_bulk_ai(payload: vision_svc.AiBatchInput):
    return vision_svc.submit_bulk_ai(payload)


@router.post("/vision/analyze-image")
async def analyze_image_stateless(
    file: UploadFile = File(...),
    mode: Literal["pipeline", "audit"] = Form("pipeline"),
    target_subject: str = Form(""),
    discipline: str = Form(""),
    subfield: str = Form(""),
    image_type: str = Form(""),
    knowledge_point: str = Form(""),
    description: str = Form(""),
    x_vision_token: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
):
    expected = config.vision_analyze_token()
    if expected:
        supplied = (x_vision_token or "").strip()
        if not supplied and authorization and authorization.lower().startswith("bearer "):
            supplied = authorization[7:].strip()
        if not supplied or not hmac.compare_digest(supplied, expected):
            raise BusinessError(401, "未授权访问视觉分析接口")

    max_bytes = min(constants.MAX_IMAGE_DOWNLOAD_MIB, 30) * constants.MIB
    raw = await file.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise BusinessError(413, "上传图片过大（上限 30 MiB）")
    return await run_in_threadpool(
        vision_svc.analyze_image_bytes,
        raw,
        filename=file.filename or "",
        mode=mode,
        target_subject=target_subject,
        annotation={
            "discipline": discipline,
            "subfield": subfield,
            "image_type": image_type,
            "knowledge_point": knowledge_point,
            "description": description,
        },
    )
