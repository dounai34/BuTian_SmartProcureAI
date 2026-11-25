from hashlib import sha256
from io import BytesIO
from typing import Literal
from zipfile import ZIP_DEFLATED, ZipFile
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import Field
from app.common.schemas import Contract

from app.core.security import User
from app.infra.database import DB
from app.infra.idempotency import once
from app.modules.accounts.project_roles import require_project_role
from app.modules.approval.schemas import ApprovalCreate, DecisionCreate, TaskAction
from app.modules.approval.exports import EXPORTERS, MEDIA_TYPES, parts
from app.modules.approval.models import ApprovalDecision, ApprovalTask, Report
from sqlalchemy import select
from app.infra.object_store import StorageConfigurationError
from app.modules.approval.service import ApprovalService, REPORT_PREFIX, digest, report_view
from app.modules.approval.routing import assignments, reviewer_views
from app.modules.documents.models import Attachment
from app.modules.documents.previews import render_preview
from app.modules.documents.router import original_data, original_response


router = APIRouter(prefix="/api/v1", tags=["采购审批与报告"])


@router.get("/projects/{project_id}/approval-tasks")
def tasks(project_id: UUID, db: DB, actor: User):
    return ApprovalService(db, actor).list(project_id)


@router.post("/projects/{project_id}/approval-tasks", status_code=201)
def submit(project_id: UUID, body: ApprovalCreate, request: Request, db: DB, actor: User):
    require_project_role(db, actor, project_id, 'buyer')
    return once(db, actor, request, body, lambda tx: ApprovalService(tx, actor).submit(project_id, body, request.app.state.settings))


@router.get("/approval-tasks/{task_id}")
def detail(task_id: UUID, db: DB, actor: User):
    service = ApprovalService(db, actor)
    return service.detail(service.task(task_id))


@router.post("/approval-tasks/{task_id}/decisions")
def decide(task_id: UUID, body: DecisionCreate, request: Request, db: DB, actor: User):
    task = ApprovalService(db, actor).task(task_id)
    require_project_role(db, actor, task.project_id, 'approver')
    route = task.snapshot.get('approval_route') or [[task.approver]]
    if not any(actor.name in step for step in route):
        raise HTTPException(403, '仅指定审批人员可处理')
    return once(db, actor, request, body, lambda tx: ApprovalService(tx, actor).decide(task_id, body))


@router.get("/approval-tasks/{task_id}/evidence/{evidence_id}/preview")
def historical_evidence(task_id: UUID, evidence_id: UUID, attachment_id: UUID, request: Request, db: DB,
                        actor: User, download: bool = False):
    task = ApprovalService(db, actor).task(task_id)
    if task.status == "PENDING":
        raise HTTPException(409, "审批尚未结束，请通过当前附件查看原件")
    if digest(task.snapshot) != task.snapshot_hash:
        raise HTTPException(503, "审批快照完整性校验失败")

    selected = task.snapshot["selected"]
    span = next((row for group in ("requirements", "risks") for item in selected[group] for row in item["evidence"]
                 if row["id"] == str(evidence_id) and row["attachment_id"] == str(attachment_id)), None)
    attachment = db.get(Attachment, attachment_id) if span is not None else None
    if attachment is None or attachment.quotation_version_id != task.quotation_version_id:
        raise HTTPException(404, "找不到该审批快照引用的证据")

    storage = request.app.state.storage
    if download:
        return original_response(attachment, original_data(storage, attachment), download=True)
    return render_preview(storage, attachment, span)


@router.post("/approval-tasks/{task_id}/withdraw")
def withdraw(task_id: UUID, body: TaskAction, request: Request, db: DB, actor: User):
    task = ApprovalService(db, actor).task(task_id)
    require_project_role(db, actor, task.project_id, "buyer")
    if task.submitted_by != actor.name:
        raise HTTPException(403, "仅原送审人可撤回申请")
    return once(db, actor, request, body, lambda tx: ApprovalService(tx, actor).withdraw(task_id, body))


@router.post("/approval-tasks/{task_id}/report")
def create_report(task_id: UUID, db: DB, actor: User, request: Request):
    storage = request.app.state.storage if request.app.state.settings.report_oss else None
    try:
        return ApprovalService(db, actor).generate_report(task_id, storage=storage)
    except StorageConfigurationError as exc:
        raise HTTPException(503, str(exc)) from exc


@router.get("/reports/{report_id}")
def metadata(report_id: UUID, db: DB, actor: User):
    return report_view(ApprovalService(db, actor).report(report_id))


Format = Literal["html", "pdf", "docx", "xlsx"]


class BatchExport(Contract):
    report_ids: list[UUID] = Field(min_length=1, max_length=10)
    format: Format = "pdf"


def frozen_content(storage, report):
    try:
        content = (storage.get(report.object_key, prefix=REPORT_PREFIX)
                   if report.object_key else report.content.encode())
    except Exception as exc:
        raise HTTPException(503, "报告暂无法读取，请检查 OSS 后重试") from exc
    if sha256(content).hexdigest() != report.content_hash:
        raise HTTPException(503, "报告完整性校验失败")
    return content


def export_content(service, storage, report, format):
    canonical = frozen_content(storage, report)
    if format == "html":
        return canonical
    task = service.task(report.task_id)
    if digest(task.snapshot) != task.snapshot_hash:
        raise HTTPException(503, "审批快照完整性校验失败")
    decision = service.db.get(ApprovalDecision, task.id)
    if decision is None or decision.outcome != "APPROVE":
        raise HTTPException(409, "正式报告尚未完成人工批准")
    reviewers = reviewer_views(assignments(service.db, task.id))
    try:
        return EXPORTERS[format](list(parts(task, decision, report, reviewers)))
    except FileNotFoundError as exc:
        raise HTTPException(503, str(exc)) from exc


def file_response(content, name, media_type):
    return Response(content, media_type=media_type, headers={
        "Content-Disposition": f'attachment; filename="{name}"',
        "Cache-Control": "private, no-store",
        "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'",
        "X-Content-Type-Options": "nosniff",
    })


@router.get("/reports/{report_id}/download")
def download(report_id: UUID, db: DB, actor: User, request: Request, format: Format = "html"):
    service = ApprovalService(db, actor)
    report = service.report(report_id)
    content = export_content(service, request.app.state.storage, report, format)
    return file_response(content, f"smartprocure-{report.id}.{format}", MEDIA_TYPES[format])


@router.get("/projects/{project_id}/reports")
def reports(project_id: UUID, db: DB, actor: User):
    service = ApprovalService(db, actor)
    service.project(project_id)
    rows = db.execute(select(Report.id, Report.created_at, ApprovalTask.snapshot)
                      .join(ApprovalTask, ApprovalTask.id == Report.task_id).where(ApprovalTask.project_id == project_id)
                      .order_by(Report.created_at.desc(), Report.id.desc()).limit(50)).all()
    return [{"id": row.id, "created_at": row.created_at, "supplier": row.snapshot["selected"]["supplier_name"],
             "version": row.snapshot["selected"]["version"]} for row in rows]


@router.post("/projects/{project_id}/reports/export")
def bulk_export(project_id: UUID, body: BatchExport, request: Request, db: DB, actor: User):
    service = ApprovalService(db, actor)
    service.project(project_id)
    reports = [service.report(identifier) for identifier in dict.fromkeys(body.report_ids)]
    if any(service.task(report.task_id).project_id != project_id for report in reports):
        raise HTTPException(404, "报告不属于此项目")
    buffer = BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as bundle:
        for report in reports:
            content = export_content(service, request.app.state.storage, report, body.format)
            bundle.writestr(f"smartprocure-{report.id}.{body.format}", content)
    return file_response(buffer.getvalue(), f"smartprocure-{project_id}-reports.zip", "application/zip")
