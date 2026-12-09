"""Projects, delivery batches, dataset ZIP import, and streaming export routes."""
from __future__ import annotations

from fastapi import APIRouter, File, Query, UploadFile
from fastapi.responses import StreamingResponse

from ..assets import export as export_svc
from ..batches import service as batches_svc

router = APIRouter(prefix="/api/v1")


@router.get("/projects")
def list_projects():
    return {"items": batches_svc.list_projects()}


@router.post("/projects", status_code=201)
def create_project(payload: batches_svc.ProjectInput):
    return batches_svc.create_project(payload)


@router.get("/deliveries")
def list_deliveries(
    archived: bool = False,
    project_id: str = "",
    limit: int = Query(200, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    return batches_svc.list_delivery_batches(archived=archived, project_id=project_id, limit=limit, offset=offset)


@router.post("/deliveries", status_code=201)
def create_delivery(payload: batches_svc.DeliveryBatchCreateInput):
    return batches_svc.create_delivery_batch(payload)


@router.post("/deliveries/{batch_id}/archive")
def archive_delivery(batch_id: str):
    return batches_svc.archive_delivery_batch(batch_id, archive=True)


@router.post("/deliveries/{batch_id}/unarchive")
def unarchive_delivery(batch_id: str):
    return batches_svc.archive_delivery_batch(batch_id, archive=False)


@router.post("/deliveries/import")
async def import_delivery(file: UploadFile = File(...)):
    return await batches_svc.import_dataset_zip(file)


@router.get("/deliveries/{batch_id}/export")
def export_delivery(batch_id: str):
    return StreamingResponse(
        export_svc.export_delivery_zip_stream(batch_id),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="dataset-{batch_id[:8]}.zip"'},
    )
