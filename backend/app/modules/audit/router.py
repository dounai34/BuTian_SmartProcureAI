from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import literal, select, union_all

from app.core.security import Buyer, User
from app.infra.database import DB
from app.modules.audit.models import AuditEvent, ProcurementEvent
from app.modules.accounts.project_roles import project_role, require_project_role


router = APIRouter(prefix="/api/v1", tags=["采购审计"])


@router.get("/projects/{project_id}/audit-events")
def events(project_id: UUID, db: DB, actor: User, task_id: UUID | None = None,
           action: str | None = None, resource_id: UUID | None = None, limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)):
    if actor.role in {"requester", "admin"} and project_role(db, actor, project_id) is None:
        raise HTTPException(403, "需要采购、审批或审计人员权限")
    require_project_role(db, actor, project_id, "buyer", "approver", "auditor")
    approval = select(AuditEvent.id, AuditEvent.task_id, AuditEvent.task_id.label("resource_id"),
                      AuditEvent.actor, AuditEvent.action, AuditEvent.occurred_at, AuditEvent.detail,
                      literal(None).label("request_id")).where(AuditEvent.project_id == project_id)
    if task_id:
        rows = approval.where(AuditEvent.task_id == task_id).subquery()
    else:
        procurement = select(ProcurementEvent.id, literal(None).label("task_id"), ProcurementEvent.resource_id,
                             ProcurementEvent.actor, ProcurementEvent.action, ProcurementEvent.occurred_at,
                             ProcurementEvent.detail, ProcurementEvent.request_id).where(
            ProcurementEvent.project_id == project_id, ProcurementEvent.organization_id == actor.organization_id,
        )
        rows = union_all(approval, procurement).subquery()
    statement = select(rows)
    if action:
        statement = statement.where(rows.c.action == action)
    if resource_id:
        statement = statement.where(rows.c.resource_id == resource_id)
    return [dict(row) for row in db.execute(statement.order_by(rows.c.occurred_at.desc(), rows.c.id.desc())
                                            .limit(limit).offset(offset)).mappings()]


@router.get("/organization/audit-events")
def organization_events(db: DB, actor: Buyer, action: str | None = None,
                        limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)):
    rows = select(ProcurementEvent).where(ProcurementEvent.organization_id == actor.organization_id,
                                          ProcurementEvent.project_id.is_(None))
    if action:
        rows = rows.where(ProcurementEvent.action == action)
    return [{"id": row.id, "task_id": None, "resource_id": row.resource_id, "actor": row.actor,
             "action": row.action, "occurred_at": row.occurred_at, "detail": row.detail,
             "request_id": row.request_id} for row in db.scalars(
                rows.order_by(ProcurementEvent.occurred_at.desc(), ProcurementEvent.id.desc()).limit(limit).offset(offset)
             )]
