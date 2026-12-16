"""FastAPI application factory and exception handlers."""
from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from . import config, constants, jobs
from .api import ai_batches, alerts, assets, auth, batches, collection, model_calls, overview, settings, sites
from .errors import BusinessError


def create_app() -> FastAPI:
    application = FastAPI(title="Visual Knowledge V2", version=constants.APP_VERSION)
    cors_origins = config.cors_allow_origins()
    if cors_origins:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_credentials="*" not in cors_origins,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    @application.exception_handler(BusinessError)
    async def handle_business_error(_request: Request, exc: BusinessError):
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    @application.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, exc: RequestValidationError):
        if request.url.path.startswith("/api/v1/settings/llm/providers"):
            # Provider input can include a new API key even when a different field fails validation.
            safe_errors = [{k: err[k] for k in ("loc", "msg", "type")} for err in exc.errors()]
            return JSONResponse(status_code=422, content={"detail": safe_errors})
        return await request_validation_exception_handler(request, exc)

    @application.exception_handler(jobs.JobConflict)
    async def handle_job_conflict(_request: Request, exc: jobs.JobConflict):
        return JSONResponse(status_code=409, content={"detail": str(exc) or "已有任务正在处理该资源"})

    application.include_router(overview.router)
    application.include_router(model_calls.router)
    application.include_router(alerts.router)
    application.include_router(auth.router)
    application.include_router(sites.router)
    application.include_router(collection.router)
    application.include_router(assets.router)
    application.include_router(ai_batches.router)
    application.include_router(batches.router)
    application.include_router(settings.router)
    return application


app = create_app()
