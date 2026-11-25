from contextlib import asynccontextmanager
import logging
from time import monotonic
from uuid import uuid4
from starlette.concurrency import run_in_threadpool
from app.modules.operations.telemetry import record, trace

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from app.infra.api_errors import api_error
from sqlalchemy import select

from app.core.config import Settings
from app.core.security import User
from app.infra.database import DB, make_engine
from app.infra.object_store import make_storage
from app.modules.accounts.router import router as accounts_router
from app.modules.operations.inbox import router as inbox_router
from app.modules.operations.router import router as operations_router
from app.modules.approval.router import router as approval_router
from app.modules.audit.router import router as audit_router
from app.modules.compliance.router import router as compliance_router
from app.modules.compliance.imports import router as policy_import_router
from app.modules.documents.router import router as documents_router
from app.modules.documents.previews import router as previews_router
from app.modules.evaluation.router import router as evaluation_router
from app.modules.evaluation.rule_sets import router as rules_router
from app.modules.procurement.router import router
from app.modules.procurement.quotation_comparison import router as quotation_comparison_router
from app.modules.procurement.fulfillment import router as fulfillment_router
from app.modules.procurement.gaps import router as gaps_router
from app.modules.procurement.gap_tasks import router as gap_tasks_router
from app.modules.procurement.project_workflow import router as project_workflow_router
from app.modules.procurement.requirement_imports import router as requirement_import_router
from app.modules.procurement.supplier_master import router as supplier_master_router
from app.modules.procurement.suppliers import router as suppliers_router
from app.modules.procurement.qualification_lifecycle import router as qualification_router
from app.modules.procurement.service import ProcurementConflict, ProcurementNotFound


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        yield
    finally:
        app.state.engine.dispose()


def create_app(settings: Settings | None = None) -> FastAPI:
    app = FastAPI(title="补天采购", lifespan=lifespan)
    app.state.settings = settings or Settings.from_environment()
    app.state.engine = make_engine(app.state.settings.database_url)
    app.state.storage = make_storage()
    app.include_router(router)
    app.include_router(fulfillment_router)
    app.include_router(gaps_router)
    app.include_router(gap_tasks_router)
    app.include_router(project_workflow_router)
    app.include_router(quotation_comparison_router)
    app.include_router(requirement_import_router)
    app.include_router(documents_router)
    app.include_router(previews_router)
    app.include_router(evaluation_router)
    app.include_router(rules_router)
    app.include_router(compliance_router)
    app.include_router(policy_import_router)
    app.include_router(approval_router)
    app.include_router(audit_router)
    app.include_router(accounts_router)
    app.include_router(suppliers_router)
    app.include_router(supplier_master_router)
    app.include_router(qualification_router)
    app.include_router(operations_router)
    app.include_router(inbox_router)

    @app.middleware("http")
    async def request_metrics(request: Request, call_next):
        request_id = uuid4().hex
        request.state.request_id = request_id
        started = monotonic()
        token = trace.set(request_id)
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            response.headers["X-Request-ID"] = request_id
            return response
        finally:
            route = getattr(request.scope.get("route"), "path", "unmatched")
            trace.reset(token)
            if route not in {"/api/v1/operations", "/api/v1/health", "unmatched"}:
                await run_in_threadpool(record, app.state.engine, request.method + " " + route, started, str(status), correlation=request_id)
            logging.getLogger("uvicorn.error").info(
                "request_id=%s method=%s route=%s status=%d duration_ms=%d",
                request_id, request.method, route, status, (monotonic() - started) * 1000,
            )

    @app.get("/api/v1/health")
    def health(db: DB):
        db.execute(select(1))
        return {"status": "ok"}

    @app.get("/api/v1/me")
    def me(actor: User):
        return {"name": actor.name, "role": actor.role}

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        return api_error(request, exc.status_code, exc.detail, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def request_validation(request: Request, exc: RequestValidationError):
        details = [{key: row[key] for key in ("type", "loc", "msg") if key in row} for row in exc.errors()]
        return api_error(request, 422, details)

    @app.exception_handler(ProcurementNotFound)
    async def not_found(request: Request, exc: ProcurementNotFound):
        return api_error(request, 404, str(exc))

    @app.exception_handler(ProcurementConflict)
    async def conflict(request: Request, exc: ProcurementConflict):
        return api_error(request, 409, str(exc))

    return app


app = create_app()
