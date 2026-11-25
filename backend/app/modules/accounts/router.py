from datetime import datetime, timezone
from hashlib import sha256
from secrets import token_urlsafe
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import Field, StringConstraints, model_validator
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.common.schemas import Contract
from app.core.security import Admin, User
from app.modules.accounts.organizations import DEFAULT_ORGANIZATION, Organization
from app.modules.accounts.project_roles import require_project_role
from app.modules.audit.events import record_event
from app.infra.database import DB
from app.modules.accounts.models import Account
from app.modules.accounts.roles import DEMO_NAMES, active_role
from app.modules.approval.models import ApprovalTask
from app.modules.approval.routing import pending_assignment
from app.modules.procurement.models import Project, ProjectMember
from app.modules.procurement.repository import ProcurementRepository


router = APIRouter(prefix="/api/v1", tags=["账号与项目权限"])
Principal = Annotated[str, StringConstraints(min_length=3, max_length=80, pattern=r"^[a-z0-9][a-z0-9_-]+$")]


class OrganizationCreate(Contract):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


@router.get("/organizations")
def organizations(db: DB, actor: Admin):
    return [{"id": row.id, "name": row.name} for row in db.scalars(select(Organization).order_by(Organization.name))]


@router.post("/organizations", status_code=201)
def create_organization(body: OrganizationCreate, db: DB, actor: Admin):
    org = Organization(name=body.name)
    db.add(org)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "组织名称已存在") from exc
    return {"id": org.id, "name": org.name}


class AccountCreate(Contract):
    organization_id: UUID = DEFAULT_ORGANIZATION
    name: Principal
    display_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    role: Literal["buyer", "requester", "approver", "auditor"]


class AccountStatus(Contract):
    enabled: bool


class MemberRole(Contract):
    role: Literal["buyer", "requester", "approver", "auditor"]


class ProjectAccess(Contract):
    approver: Principal | None = None
    approval_route: list[list[Principal]] = Field(default_factory=list, max_length=5)

    @model_validator(mode="after")
    def validate_route(self):
        names = [name for step in self.approval_route for name in step]
        if any(not 1 <= len(step) <= 5 for step in self.approval_route) or len(set(names)) != len(names):
            raise ValueError("每级须含 1–5 位审批人，审批人不得重复")
        if self.approver and names:
            raise ValueError("请选择单人审批或多级审批")
        return self


def account_view(account):
    return {key: getattr(account, key) for key in ("name", "display_name", "role", "organization_id", "enabled", "created_at")}


def issue_key(account):
    key = "sp_" + token_urlsafe(32)
    account.token_hash = sha256(key.encode()).hexdigest()
    return key


@router.get("/accounts")
def accounts(db: DB, actor: Admin):
    return [account_view(row) for row in db.scalars(select(Account).order_by(Account.name))]


@router.post("/accounts", status_code=201)
def create_account(body: AccountCreate, db: DB, actor: Admin, response: Response):
    if body.name in {*DEMO_NAMES.values(), "system-admin", "workflow"}:
        raise HTTPException(422, "账号名称为系统保留名称")
    if db.get(Organization, body.organization_id) is None:
        raise HTTPException(422, "找不到组织")
    account = Account(**body.model_dump(), enabled=True, created_at=datetime.now(timezone.utc))
    access_key = issue_key(account)
    db.add(account)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "账号名称已存在") from exc
    response.headers["Cache-Control"] = "no-store"
    return {**account_view(account), "access_key": access_key}


@router.post("/accounts/{name}/status")
def set_status(name: str, body: AccountStatus, db: DB, actor: Admin):
    account = db.get(Account, name, with_for_update=True)
    if not account:
        raise HTTPException(404, "找不到账号")
    if db.get_bind().dialect.name == "sqlite":
        db.execute(update(Account).where(Account.name == name).values(enabled=Account.enabled))
    if not body.enabled and db.scalar(select(ApprovalTask.id).where(
        pending_assignment(name), ApprovalTask.status == "PENDING",
    ).limit(1)):
        raise HTTPException(409, "该账号仍有待审批任务，请先处理或退回")
    account.enabled = body.enabled
    db.commit()
    return account_view(account)


@router.post("/accounts/{name}/rotate-key")
def rotate_key(name: str, db: DB, actor: Admin, response: Response):
    account = db.get(Account, name, with_for_update=True)
    if not account:
        raise HTTPException(404, "找不到账号")
    key = issue_key(account)
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"name": account.name, "access_key": key}


def managed_project(db, actor, project_id, *, lock=False):
    project = ProcurementRepository(db).get_project(project_id, actor.name, organization_id=actor.organization_id, lock=lock)
    if not project:
        raise HTTPException(404, "找不到采购项目")
    if lock and db.get_bind().dialect.name == "sqlite":
        result = db.execute(update(Project).where(Project.id == project_id, Project.trashed_at.is_(None))
                            .values(name=Project.name))
        if not result.rowcount:
            raise HTTPException(404, "找不到采购项目")
        db.refresh(project)
    require_project_role(db, actor, project_id, "buyer")
    return project


@router.get("/projects/{project_id}/access")
def access(project_id: UUID, db: DB, actor: User, request: Request):
    project = managed_project(db, actor, project_id)
    settings = request.app.state.settings
    members = sorted(project.members, key=lambda row: row.principal)
    return {
        "approver": project.approver_principal,
        "approval_route": project.approval_route or [],
        "members": [{"name": row.principal, "role": effective_member_role(db, settings, project, row)} for row in members],
        "demo_approver_available": bool(settings.approver_key) and actor.name == DEMO_NAMES["buyer"] and project.organization_id == DEFAULT_ORGANIZATION,
    }


@router.post("/projects/{project_id}/members/{name}", status_code=204)
def add_member(project_id: UUID, name: Principal, db: DB, actor: User, request: Request):
    project = managed_project(db, actor, project_id, lock=True)
    if not active_role(db, request.app.state.settings, name, organization_id=project.organization_id):
        raise HTTPException(422, "请选择本组织内已启用的账号")
    if not db.get(ProjectMember, (project_id, name)):
        db.add(ProjectMember(project_id=project_id, principal=name))
        record_event(db, actor, 'MEMBER_ADDED', project_id, project_id=project_id, detail={'member': name})
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            if not db.get(ProjectMember, (project_id, name)):
                raise HTTPException(409, "成员已变化，请刷新") from exc


def effective_member_role(db, settings, project, member):
    base_role = active_role(db, settings, member.principal, organization_id=project.organization_id)
    return (member.role or base_role) if base_role else None


@router.post("/projects/{project_id}/members/{name}/role", status_code=204)
def change_project_role(project_id: UUID, name: Principal, body: MemberRole, db: DB, actor: User, request: Request):
    project = managed_project(db, actor, project_id, lock=True)
    member = db.get(ProjectMember, (project_id, name))
    if not member or not effective_member_role(db, request.app.state.settings, project, member):
        raise HTTPException(404, "找不到已启用的项目成员")
    if name == actor.name:
        raise HTTPException(409, "请由另一位项目采购人员调整你的角色")
    pending = db.scalar(select(ApprovalTask.id).where(
        ApprovalTask.project_id == project_id, pending_assignment(name), ApprovalTask.status == "PENDING",
    ).limit(1))
    assigned = any(name in step for step in (project.approval_route or []))
    if body.role != "approver" and (name == project.approver_principal or pending or assigned):
        raise HTTPException(409, "请先处理待审批任务并更换指定审批人")
    previous = effective_member_role(db, request.app.state.settings, project, member)
    if previous != body.role:
        member.role = body.role
        record_event(db, actor, 'MEMBER_ROLE_CHANGED', project_id, project_id=project_id,
                     detail={'member': name, 'previous': previous, 'role': body.role})
    db.commit()


@router.delete("/projects/{project_id}/members/{name}", status_code=204)
def remove_member(project_id: UUID, name: Principal, db: DB, actor: User):
    project = managed_project(db, actor, project_id, lock=True)
    member = db.get(ProjectMember, (project_id, name))
    if not member:
        return
    if name == actor.name or name == project.approver_principal or any(name in step for step in (project.approval_route or [])):
        raise HTTPException(409, "请保留当前操作者，并先更换该项目的指定审批人")
    if db.scalar(select(ApprovalTask.id).where(
        ApprovalTask.project_id == project_id, pending_assignment(name), ApprovalTask.status == "PENDING",
    )):
        raise HTTPException(409, "该成员还有待审批任务")
    db.delete(member)
    record_event(db, actor, 'MEMBER_REMOVED', project_id, project_id=project_id, detail={'member': name})
    db.commit()


@router.post("/projects/{project_id}/access")
def set_approver(project_id: UUID, body: ProjectAccess, db: DB, actor: User, request: Request):
    project = managed_project(db, actor, project_id, lock=True)
    names = [name for step in body.approval_route for name in step] or ([body.approver] if body.approver else [])
    for name in names:
        member = db.get(ProjectMember, (project_id, name))
        if not member or effective_member_role(db, request.app.state.settings, project, member) != "approver":
            raise HTTPException(422, "请先将启用的审批员账号添加为项目成员")
    if db.scalar(select(ApprovalTask.id).where(ApprovalTask.project_id == project_id, ApprovalTask.status == "PENDING")):
        raise HTTPException(409, "请先处理已有审批任务，再更换审批人")
    route = body.approval_route or None
    if project.approver_principal != body.approver or project.approval_route != route:
        record_event(db, actor, 'APPROVER_CHANGED', project_id, project_id=project_id,
                     detail={'previous': project.approver_principal, 'approver': body.approver,
                             'previous_route': project.approval_route, 'approval_route': route})
        project.approver_principal = body.approver
        project.approval_route = route
    db.commit()
    return {"approver": project.approver_principal, "approval_route": project.approval_route or []}
