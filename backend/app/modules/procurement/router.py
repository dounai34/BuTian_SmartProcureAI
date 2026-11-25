from datetime import datetime, timezone
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.core.security import User
from app.modules.accounts.project_roles import project_role, require_project_role, require_resource_role
from app.modules.procurement.models import Quotation, RequirementVersion
from app.infra.database import DB
from app.infra.idempotency import once
from app.modules.procurement.project_purge import request_purge, trash_view
from app.modules.procurement.repository import ProcurementRepository
from app.modules.procurement.schemas import (
    ProjectCreate, ProjectDetail, ProjectPurgeRequest, ProjectUpdate, ProjectView, QuotationCreate, QuotationVersionCreate,
    QuotationVersionView, QuotationView, QuotationVoid, RequirementCreate, RequirementDraftUpdate, RequirementView, TrashedProjectView,
)
from app.modules.procurement.service import ProcurementService


router = APIRouter(prefix="/api/v1", tags=["采购工作台"])


def get_service(db: DB):
    return ProcurementService(ProcurementRepository(db))


Service = Annotated[ProcurementService, Depends(get_service)]


@router.get("/projects", response_model=list[ProjectView])
def list_projects(service: Service, actor: User, db: DB):
    return [{**ProjectView.model_validate(row).model_dump(), "role": project_role(db, actor, row.id)}
            for row in service.list_projects(actor)]


@router.post("/projects", response_model=ProjectView, status_code=201)
def create_project(body: ProjectCreate, request: Request, db: DB, actor: User):
    if actor.role not in {"buyer", "requester"}:
        raise HTTPException(403, "只有采购人员或需求人可创建项目")
    assign_demo_buyer = actor.name == "requester-demo" and bool(request.app.state.settings.buyer_key)
    def save(tx):
        project = ProcurementService(ProcurementRepository(tx)).create_project(body, actor, assign_demo_buyer=assign_demo_buyer)
        return ProjectView.model_validate(project).model_copy(update={'role': actor.role})

    return once(db, actor, request, body, save)


@router.get("/projects/trash", response_model=list[TrashedProjectView])
def list_trashed_projects(service: Service, actor: User, db: DB):
    rows = [row for row in service.list_projects(actor, trashed=True)
            if project_role(db, actor, row.id, include_trashed=True) == "buyer"]
    if actor.role != "buyer" and not rows and not any(project_role(db, actor, row.id) == "buyer" for row in service.list_projects(actor)):
        raise HTTPException(403, "需要项目采购人员权限")
    return [trash_view(db, row) for row in rows]


@router.post("/projects/{project_id}/trash", status_code=204)
def trash_project(project_id: UUID, service: Service, actor: User, db: DB):
    require_project_role(db, actor, project_id, "buyer", include_trashed=True)
    service.set_project_trashed(project_id, actor, trashed=True)


@router.post("/projects/{project_id}/restore", status_code=204)
def restore_project(project_id: UUID, service: Service, actor: User, db: DB):
    require_project_role(db, actor, project_id, "buyer", include_trashed=True)
    service.set_project_trashed(project_id, actor, trashed=False)


@router.post("/projects/{project_id}/purge", status_code=202, response_model=TrashedProjectView)
def purge_project(project_id: UUID, body: ProjectPurgeRequest, db: DB, actor: User):
    require_project_role(db, actor, project_id, "buyer", include_trashed=True)
    project = request_purge(db, project_id, actor.name, datetime.now(timezone.utc), expected=body.trashed_at)
    result = trash_view(db, project)
    db.commit()
    return result


@router.get("/projects/{project_id}", response_model=ProjectDetail)
def project_detail(project_id: UUID, service: Service, actor: User, db: DB):
    detail = service.project_detail(project_id, actor)
    return detail.model_copy(update={"role": project_role(db, actor, project_id)})


@router.put("/projects/{project_id}", response_model=ProjectView)
def update_project(project_id: UUID, body: ProjectUpdate, request: Request, actor: User, db: DB):
    role = require_project_role(db, actor, project_id, "buyer")
    return once(db, actor, request, body, lambda tx: ProjectView.model_validate(
        ProcurementService(ProcurementRepository(tx)).update_project(project_id, body, actor)
    ).model_copy(update={"role": role}))


@router.post("/projects/{project_id}/requirement-versions", response_model=RequirementView, status_code=201)
def create_requirement(project_id: UUID, body: RequirementCreate, request: Request, actor: User, db: DB):
    require_project_role(db, actor, project_id, "buyer", "requester")
    return once(db, actor, request, body, lambda tx: RequirementView.model_validate(
        ProcurementService(ProcurementRepository(tx)).create_requirement(project_id, body, actor)))


@router.put("/requirement-versions/{version_id}", response_model=RequirementView)
def update_draft(version_id: UUID, body: RequirementDraftUpdate, request: Request, actor: User, db: DB):
    require_resource_role(db, actor, RequirementVersion, version_id, "buyer", "requester")
    return once(db, actor, request, body, lambda tx: RequirementView.model_validate(
        ProcurementService(ProcurementRepository(tx)).update_requirement(version_id, body, actor)))


@router.post("/requirement-versions/{version_id}/copy", response_model=RequirementView, status_code=201)
def copy_draft(version_id: UUID, request: Request, actor: User, db: DB):
    require_resource_role(db, actor, RequirementVersion, version_id, "buyer", "requester")
    return once(db, actor, request, {}, lambda tx: RequirementView.model_validate(
        ProcurementService(ProcurementRepository(tx)).copy_requirement(version_id, actor)))


@router.post("/requirement-versions/{version_id}/publish", response_model=RequirementView)
def publish(version_id: UUID, service: Service, actor: User, db: DB, draft_revision: int | None = Query(None, ge=1)):
    require_resource_role(db, actor, RequirementVersion, version_id, "buyer")
    return service.publish(version_id, actor, draft_revision)


@router.post("/projects/{project_id}/quotations", response_model=QuotationView, status_code=201)
def create_quotation(project_id: UUID, body: QuotationCreate, request: Request, actor: User, db: DB):
    require_project_role(db, actor, project_id, "buyer")
    return once(db, actor, request, body, lambda tx: QuotationView.model_validate(
        ProcurementService(ProcurementRepository(tx)).create_quotation(project_id, body, actor)))


@router.post("/quotations/{quotation_id}/versions", response_model=QuotationVersionView, status_code=201)
def revise_quotation(quotation_id: UUID, body: QuotationVersionCreate, request: Request, actor: User, db: DB):
    require_resource_role(db, actor, Quotation, quotation_id, "buyer")
    return once(db, actor, request, body, lambda tx: QuotationVersionView.model_validate(
        ProcurementService(ProcurementRepository(tx)).revise_quotation(quotation_id, body, actor)))


@router.post("/quotations/{quotation_id}/void", response_model=QuotationView)
def void_quotation(quotation_id: UUID, body: QuotationVoid, request: Request, actor: User, db: DB):
    require_resource_role(db, actor, Quotation, quotation_id, "buyer")
    return once(db, actor, request, body, lambda tx: QuotationView.model_validate(
        ProcurementService(ProcurementRepository(tx)).void_quotation(quotation_id, body, actor)))
