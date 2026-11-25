from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request

from app.core.security import User
from app.modules.accounts.project_roles import project_role, require_project_role
from app.infra.database import DB
from app.infra.idempotency import once
from app.modules.evaluation.schemas import EvaluationCreate, ReviewBatch
from app.modules.evaluation.service import EvaluationService, run_detail
from app.modules.procurement.fulfillment import download_fulfillment
from app.modules.procurement.supplier_models import SupplierFulfillment


router = APIRouter(prefix="/api/v1", tags=["供应商评估"])


@router.get("/projects/{project_id}/evaluation-runs")
def list_runs(project_id: UUID, db: DB, actor: User):
    return EvaluationService(db, actor).list_runs(project_id)


@router.post("/projects/{project_id}/evaluation-runs", status_code=202)
def start(project_id: UUID, body: EvaluationCreate, request: Request, db: DB, actor: User):
    if actor.role != "buyer" and not project_role(db, actor, project_id):
        raise HTTPException(403, "需要项目采购人员权限")
    require_project_role(db, actor, project_id, "buyer")
    return once(db, actor, request, body, lambda tx: run_detail(EvaluationService(tx, actor).start(project_id, body)))


@router.get("/evaluation-runs/{run_id}")
def detail(run_id: UUID, db: DB, actor: User):
    return run_detail(EvaluationService(db, actor).get_run(run_id))


def result_page(run, rows, cursor, limit):
    start = 0
    if cursor:
        start = next((index + 1 for index, row in enumerate(rows) if row["key"] == cursor), None)
        if start is None:
            raise HTTPException(422, "游标不属于此评估结果")
    page = rows[start:start + limit]
    return {"run_id": run.id, "items": page, "next_cursor": page[-1]["key"] if start + limit < len(rows) else None}


@router.get("/evaluation-runs/{run_id}/findings")
def findings(run_id: UUID, db: DB, actor: User, limit: int = Query(50, ge=1, le=100),
             cursor: str | None = Query(None, max_length=80)):
    run = EvaluationService(db, actor).get_run(run_id)
    rows = [{"key": candidate["quotation_version_id"] + ":" + finding["item_id"],
             "quotation_version_id": candidate["quotation_version_id"], **finding}
            for candidate in (run.result or {}).get("candidates", []) for finding in candidate["findings"]]
    return result_page(run, sorted(rows, key=lambda row: row["key"]), cursor, limit)


@router.get("/evaluation-runs/{run_id}/scorecards")
def scorecards(run_id: UUID, db: DB, actor: User, limit: int = Query(20, ge=1, le=100),
               cursor: str | None = Query(None, max_length=36)):
    run = EvaluationService(db, actor).get_run(run_id)
    rows = [{"key": row["quotation_version_id"], **{field: row[field] for field in
             ("quotation_version_id", "eligibility", "scoring_status", "rank", "score", "components")}}
            for row in (run.result or {}).get("candidates", [])]
    rows.sort(key=lambda row: (row["rank"] is None, row["rank"] or 0, row["key"]))
    return result_page(run, rows, cursor, limit)


@router.get("/evaluation-runs/{run_id}/fulfillment/{record_id}/original")
def fulfillment_original(run_id: UUID, record_id: UUID, request: Request, db: DB, actor: User):
    run = EvaluationService(db, actor).get_run(run_id)
    documents = [row["document"] for candidate in run.snapshot["candidates"] for row in candidate.get("fulfillment", [])
                 if row["id"] == str(record_id) and row.get("document")]
    if not documents:
        raise HTTPException(404, "该评估快照未引用这份履约原件")
    return download_fulfillment(request.app.state.storage, db.get(SupplierFulfillment, record_id),
                                digest=documents[0]["sha256"])


@router.post("/evaluation-runs/{run_id}/reviews", status_code=202)
def review(run_id: UUID, body: ReviewBatch, request: Request, db: DB, actor: User):
    service = EvaluationService(db, actor)
    run = service.get_run(run_id)
    require_project_role(db, actor, run.project_id, "buyer")
    def save(tx):
        service = EvaluationService(tx, actor)
        return run_detail(service.review(service.get_run(run_id), body))

    return once(db, actor, request, body, save)
