from datetime import date, datetime, timezone
from hashlib import sha256
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field, StringConstraints, ValidationError
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.common.schemas import Contract
from app.core.security import User
from app.infra.database import DB
from app.infra.evidence_files import download_pdf, pdf_upload, store_pdf
from app.infra.object_store import OSS_PREFIX
from app.modules.documents.materials import MaterialPurpose, lock_materials, register_material, wake_returned_workflow
from app.modules.documents.parsers import PDF
from app.modules.accounts.project_roles import require_project_role
from app.modules.accounts.roles import active_role
from app.modules.audit.events import record_event
from app.modules.documents.models import Attachment
from app.modules.documents.upload import EvidenceSubmission
from app.modules.procurement.gaps import active_gaps
from app.modules.procurement.models import ProjectMember, Quotation, QuotationVersion
from app.modules.procurement.workflow_models import GapTask


router = APIRouter(prefix="/api/v1/projects/{project_id}/gap-tasks", tags=["补件任务"])
PREFIX = "smartprocure/gaps/"
Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class Assign(Contract):
    key: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
    assignee: Annotated[str, StringConstraints(min_length=1, max_length=80)]
    due_on: date


class Change(Contract):
    action: Literal["SUBMIT", "RETURN", "CLOSE", "REASSIGN"]
    version: int = Field(ge=1)
    note: Note
    attachment_id: UUID | None = None
    purpose: MaterialPurpose | None = None
    assignee: str | None = Field(default=None, min_length=1, max_length=80)
    due_on: date | None = None


def task_view(row):
    return {key: getattr(row, key) for key in ("id", "gap", "assignee", "due_on", "status", "version", "history")}


def person(db, actor, project_id, name, settings):
    membership = db.get(ProjectMember, (project_id, name))
    base_role = active_role(db, settings, name, organization_id=actor.organization_id)
    if not membership or not base_role or (membership.role or base_role) not in {"buyer", "requester"}:
        raise HTTPException(422, "请选择本项目内已启用的采购员或需求人")


def event(action, actor, note, **detail):
    return {"action": action, "actor": actor.name, "at": datetime.now(timezone.utc).isoformat(),
            "note": note, **detail}


@router.get("")
def tasks(project_id: UUID, db: DB, actor: User):
    role = require_project_role(db, actor, project_id, "buyer", "requester")
    statement = select(GapTask).where(GapTask.project_id == project_id)
    if role != "buyer":
        statement = statement.where(GapTask.assignee == actor.name)
    rows = db.scalars(statement.order_by(GapTask.status == "CLOSED", GapTask.due_on, GapTask.id).limit(150))
    return [task_view(row) for row in rows]


@router.post("", status_code=201)
def assign(project_id: UUID, body: Assign, request: Request, db: DB, actor: User):
    require_project_role(db, actor, project_id, "buyer")
    person(db, actor, project_id, body.assignee, request.app.state.settings)
    lookup = select(GapTask).where(GapTask.project_id == project_id, GapTask.gap_key == body.key)
    row = db.scalar(lookup)
    if row:
        if (row.assignee, row.due_on) == (body.assignee, body.due_on):
            return task_view(row)
        raise HTTPException(409, "此事项已分派，请在任务中调整")
    gap = next((entry for entry in active_gaps(db, project_id) if entry["key"] == body.key
                and entry["status"] != "PROCESSING"), None)
    if not gap:
        raise HTTPException(409, "事项已变化，请刷新补件清单")
    row = GapTask(project_id=project_id, gap_key=body.key, gap=gap, assignee=body.assignee, due_on=body.due_on,
                  status="OPEN", version=1, history=[event("ASSIGN", actor, "分派任务", assignee=body.assignee,
                                                           due_on=body.due_on.isoformat())])
    db.add(row)
    try:
        db.flush()
        record_event(db, actor, "GAP_TASK_ASSIGNED", row.id, project_id=project_id)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        row = db.scalar(lookup)
        if row and (row.assignee, row.due_on) == (body.assignee, body.due_on):
            return task_view(row)
        raise HTTPException(409, "事项已分派，请刷新") from exc
    return task_view(row)


@router.post("/{task_id}/actions")
def act(project_id: UUID, task_id: UUID, body: Change, request: Request, db: DB, actor: User):
    return change_task(project_id, task_id, body, request, db, actor)


def scoped_task(project_id, task_id, db, actor):
    role = require_project_role(db, actor, project_id, "buyer", "requester")
    row = db.get(GapTask, task_id)
    if row is None or row.project_id != project_id or (role != "buyer" and row.assignee != actor.name):
        raise HTTPException(404, "找不到补件任务")
    return row, role


@router.post("/{task_id}/submission")
def submit_pdf(project_id: UUID, task_id: UUID, request: Request, form: EvidenceSubmission, db: DB, actor: User):
    file, version, note = form
    try:
        body = Change(action="SUBMIT", version=version, note=note)
    except ValidationError as exc:
        raise HTTPException(422, "请填写说明和有效的任务版本") from exc
    return change_task(project_id, task_id, body, request, db, actor, file=file)


@router.get("/{task_id}/original/{version}")
def original(project_id: UUID, task_id: UUID, version: int, request: Request, db: DB, actor: User):
    row, _ = scoped_task(project_id, task_id, db, actor)
    source = next((entry["document"] for entry in row.history
                   if entry.get("version") == version and entry.get("document")), None)
    if source is None:
        raise HTTPException(404, "找不到该次补交的 PDF")
    key = f"{actor.organization_id}/{task_id}/{source['sha256']}.pdf"
    return download_pdf(request.app.state.storage, PREFIX, key, source["sha256"], source["filename"])


def promote_submission(db, storage, row, actor, purpose):
    submission = row.history[-1]
    version_id = row.gap.get("quotation_version_id")
    if not version_id or not (submission.get("document") or submission.get("attachment_id")):
        return {}
    version_id = UUID(version_id)
    version = db.get(QuotationVersion, version_id)
    quote = db.get(Quotation, version.quotation_id) if version else None
    if quote is None or quote.project_id != row.project_id or quote.versions[-1].id != version_id:
        raise HTTPException(409, "此任务关联的报价版本已更新，请在最新版本中录入材料")
    purpose = purpose or ("CONTRACT" if row.gap["stage"] == "compliance" else "QUOTATION")
    document = submission.get("document")
    if document:
        existing = db.scalar(select(Attachment).where(Attachment.quotation_version_id == version_id,
                                                       Attachment.sha256 == document["sha256"]))
    else:
        existing = db.get(Attachment, UUID(submission["attachment_id"]))
        if existing is None or existing.quotation_version_id != version_id:
            raise HTTPException(409, "补件附件已无法关联原报价")
    if existing:
        if existing.trashed_at is not None:
            raise HTTPException(409, "请先从回收站恢复补件附件")
        if existing.purpose and existing.purpose != purpose:
            raise HTTPException(409, "补件已登记为其他用途，请按附件用途复核")
        existing.purpose = purpose
        attachment = existing
    else:
        digest = document["sha256"]
        key = f"{actor.organization_id}/{row.id}/{digest}.pdf"
        try:
            content = storage.get(key, prefix=PREFIX)
        except Exception as exc:
            raise HTTPException(503, "补件原件暂不可读，请稍后重试") from exc
        if sha256(content).hexdigest() != digest:
            raise HTTPException(503, "补件原件完整性校验失败")
        object_key = f"{version_id}/{digest}"
        store_pdf(storage, OSS_PREFIX, object_key, content)
        attachment, _ = register_material(db, version_id, document["filename"], content, digest, PDF, object_key, purpose)

    wake_returned_workflow(db, row.project_id)
    return {"attachment_id": str(attachment.id), "filename": attachment.name, "purpose": purpose}


def change_task(project_id, task_id, body, request, db, actor, *, file=None):
    row, role = scoped_task(project_id, task_id, db, actor)
    if body.action != "SUBMIT" and role != "buyer":
        raise HTTPException(403, "需要采购人员复核或调整任务")
    if body.action == "SUBMIT" and row.assignee != actor.name:
        raise HTTPException(403, "请由任务责任人提交")
    allowed = {"SUBMIT": {"OPEN"}, "RETURN": {"SUBMITTED"}, "CLOSE": {"SUBMITTED"},
               "REASSIGN": {"OPEN", "CLOSED"}}
    if body.action == "CLOSE" or (body.action == "SUBMIT" and (file is not None or body.attachment_id)):
        lock_materials(db, project_id)
        db.refresh(row)
    if row.version != body.version or row.status not in allowed[body.action]:
        raise HTTPException(409, "任务状态已变化，请刷新")
    next_status = {"SUBMIT": "SUBMITTED", "RETURN": "OPEN", "CLOSE": "CLOSED", "REASSIGN": "OPEN"}[body.action]
    values = {"status": next_status, "version": row.version + 1}
    detail = {}
    if body.action == "REASSIGN":
        if not body.due_on or not body.assignee:
            raise HTTPException(422, "请填写责任人和截止日期")
        person(db, actor, project_id, body.assignee, request.app.state.settings)
        values.update(assignee=body.assignee, due_on=body.due_on)
        detail.update(assignee=body.assignee, due_on=body.due_on.isoformat())
    if body.attachment_id:
        found = db.execute(
            select(Attachment.name, Attachment.quotation_version_id)
            .join(QuotationVersion, QuotationVersion.id == Attachment.quotation_version_id).join(Quotation)
            .where(Quotation.project_id == project_id, Attachment.id == body.attachment_id,
                   Attachment.trashed_at.is_(None))
        ).first()
        quote = row.gap.get("quotation_version_id")
        if body.action != "SUBMIT" or not found or (quote and quote != str(found.quotation_version_id)):
            raise HTTPException(422, "补交附件须属于该任务的报价版本")
        detail.update(attachment_id=str(body.attachment_id), filename=found.name)
    if file is not None:
        filename, data, digest = pdf_upload(file)
        key = f"{actor.organization_id}/{task_id}/{digest}.pdf"
        store_pdf(request.app.state.storage, PREFIX, key, data)
        detail["document"] = {"filename": filename, "sha256": digest}
    if body.action == "CLOSE":
        detail.update(promote_submission(db, request.app.state.storage, row, actor, body.purpose))
    values["history"] = [*row.history, event(body.action, actor, body.note, version=values["version"], **detail)]
    changed = db.scalar(update(GapTask).where(GapTask.id == task_id, GapTask.version == body.version)
                        .values(**values).returning(GapTask.id))
    if not changed:
        raise HTTPException(409, "任务已由其他人员更新，请刷新")
    record_event(db, actor, "GAP_TASK_UPDATED", task_id, project_id=project_id,
                 detail={"action": body.action, "version": values["version"], **detail})
    db.commit()
    db.refresh(row)
    return task_view(row)
