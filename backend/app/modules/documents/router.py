from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import PurePosixPath
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from app.common.schemas import Contract
from app.core.security import User
from app.infra.database import DB
from app.modules.audit.events import record_event
from app.infra.object_store import OSS_BACKEND, StorageConfigurationError
from app.modules.documents.models import Attachment, AttachmentPurge, ParseJob
from app.modules.documents.materials import MaterialPurpose, lock_materials, register_material, wake_returned_workflow
from app.modules.documents.parsers import MAX_UPLOAD, PDF, ParseError, inspect_upload
from app.modules.documents.purge import reference_reasons, utc_timestamp
from app.modules.documents.upload import QuotationUpload
from app.modules.operations.queue import enqueue
from app.modules.procurement.models import Project, ProjectMember, Quotation, QuotationVersion


router = APIRouter(prefix="/api/v1", tags=["报价附件"])


def authorized_versions(db: DB, actor: User, *, buyer_only=False):
    statement = (
        select(QuotationVersion.id)
        .join(Quotation)
        .join(Project, Project.id == Quotation.project_id)
        .join(ProjectMember, ProjectMember.project_id == Project.id)
        .where(ProjectMember.principal == actor.name, Project.organization_id == actor.organization_id, Project.trashed_at.is_(None))
    )
    return statement.where(func.coalesce(ProjectMember.role, actor.role) == 'buyer') if buyer_only else statement


def attachment_for(db: DB, actor: User, attachment_id: UUID, *, include_trashed: bool = False, buyer_only=False):
    query = (
        select(Attachment, ParseJob)
        .join(ParseJob)
        .where(Attachment.id == attachment_id, Attachment.quotation_version_id.in_(authorized_versions(db, actor, buyer_only=buyer_only)))
    )
    if not include_trashed:
        query = query.where(Attachment.trashed_at.is_(None))
    row = db.execute(query).first()
    if row is None:
        raise HTTPException(403 if buyer_only and actor.role != "buyer" else 404, "找不到报价附件或操作权限不足")
    return row


def material_project(db, version_id):
    return db.scalar(select(Quotation.project_id).join(QuotationVersion).where(QuotationVersion.id == version_id))


def attachment_event(db, actor, action, attachment):
    project_id = material_project(db, attachment.quotation_version_id)
    record_event(db, actor, action, attachment.id, project_id=project_id,
                 detail={'quotation_version_id': str(attachment.quotation_version_id)})


def view(attachment: Attachment, job: ParseJob):
    return {
        "id": attachment.id,
        "name": attachment.name,
        "media_type": attachment.media_type,
        "purpose": attachment.purpose,
        "size": attachment.size,
        "trashed_at": attachment.trashed_at,
        "status": job.status,
        "attempts": job.attempts,
        "error": job.error,
        "fields": job.fields or [],
        "evidence": job.evidence or [],
    }


def trash_view(attachment, job, pending, reason=None):
    return {**view(attachment, job), "retention_reason": reason,
            "trashed_at": utc_timestamp(attachment.trashed_at),
            "purge_requested_at": utc_timestamp(pending.requested_at) if pending else None,
            "purge_retry_at": utc_timestamp(pending.next_run_at) if pending and pending.attempts else None}


@router.get("/quotation-versions/{version_id}/attachments")
def list_attachments(version_id: UUID, db: DB, actor: User, trashed: bool = False):
    if db.scalar(authorized_versions(db, actor, buyer_only=trashed).where(QuotationVersion.id == version_id)) is None:
        raise HTTPException(403 if trashed and actor.role != "buyer" else 404, "找不到报价版本或无回收站权限")
    rows = db.execute(
        select(Attachment, ParseJob).join(ParseJob)
        .where(Attachment.quotation_version_id == version_id, Attachment.trashed_at.is_not(None) if trashed else Attachment.trashed_at.is_(None))
        .order_by(Attachment.created_at, Attachment.id)
    ).all()
    if not trashed or not rows:
        return [view(attachment, job) for attachment, job in rows]
    ids = [attachment.id for attachment, _ in rows]
    reasons = reference_reasons(db, material_project(db, version_id), ids)
    pending = {row.attachment_id: row for row in db.scalars(select(AttachmentPurge).where(AttachmentPurge.attachment_id.in_(ids)))}
    return [trash_view(attachment, job, pending.get(attachment.id), reasons.get(str(attachment.id))) for attachment, job in rows]


@router.post(
    "/quotation-versions/{version_id}/attachments",
    status_code=202,
    openapi_extra={"requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
        "type": "object", "required": ["file"], "properties": {"file": {"type": "string", "format": "binary"}},
    }}}}},
)
def upload(version_id: UUID, db: DB, actor: User, request: Request, file: QuotationUpload,
           purpose: MaterialPurpose | None = None):
    if db.scalar(authorized_versions(db, actor, buyer_only=True).where(QuotationVersion.id == version_id)) is None:
        raise HTTPException(403 if actor.role != "buyer" else 404, "找不到报价版本或无上传权限")
    content = file.file.read(MAX_UPLOAD + 1)
    if not content or len(content) > MAX_UPLOAD:
        raise HTTPException(413, "文件不能为空，且不得超过 10 MB")
    name = PurePosixPath((file.filename or "").replace(chr(92), "/")).name
    if not name or len(name) > 180 or any(not char.isprintable() for char in name):
        raise HTTPException(422, "文件名无效或过长")
    try:
        media_type = inspect_upload(name, content)
    except ParseError as exc:
        raise HTTPException(422, str(exc)) from exc
    digest = sha256(content).hexdigest()
    project_id = material_project(db, version_id)
    lock_materials(db, project_id)
    if db.scalar(authorized_versions(db, actor, buyer_only=True).where(QuotationVersion.id == version_id)) is None:
        raise HTTPException(404, "找不到报价版本或无上传权限")
    existing_query = (
        select(Attachment, ParseJob).join(ParseJob)
        .where(Attachment.quotation_version_id == version_id, Attachment.sha256 == digest)
    )
    existing = db.execute(existing_query).first()
    if existing and existing[0].trashed_at is not None:
        if db.get(AttachmentPurge, existing[0].id):
            raise HTTPException(409, "相同文件正在永久删除，请稍后重新上传")
        raise HTTPException(409, "回收站中已有相同内容，请先恢复该附件")
    if existing and purpose and existing[0].purpose and purpose != existing[0].purpose:
        raise HTTPException(409, "同一文件已登记为其他用途，请使用独立材料")
    object_key = existing[0].object_key if existing and existing[0].storage_backend == OSS_BACKEND else f"{version_id}/{digest}"
    storage = request.app.state.storage
    already_in_oss = existing is not None and existing[0].storage_backend == OSS_BACKEND
    try:
        if already_in_oss and storage.exists_in_oss(object_key):
            return {**view(*existing), "upload_outcome": "REUSED"}
        storage.put(object_key, content, media_type)
    except StorageConfigurationError as exc:
        raise HTTPException(503, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(503, "阿里云 OSS 写入失败，请检查 Bucket、访问权限和网络") from exc

    if existing:
        attachment, job = existing
        attachment_event(db, actor, 'ATTACHMENT_REUPLOADED', attachment)
        if already_in_oss:
            db.commit()
            return {**view(attachment, job), "upload_outcome": "RESTORED"}
        attachment.storage_backend = OSS_BACKEND
        db.commit()
        return {**view(attachment, job), "upload_outcome": "MOVED_TO_OSS"}

    try:
        attachment, job = register_material(db, version_id, name, content, digest, media_type, object_key, purpose)
        attachment_event(db, actor, "ATTACHMENT_UPLOADED", attachment)
        wake_returned_workflow(db, project_id)
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.execute(existing_query).first()
        if existing and existing[0].trashed_at is not None:
            raise HTTPException(409, "回收站中已有相同内容，请先恢复该附件") from None
        if existing:
            return {**view(*existing), "upload_outcome": "REUSED"}
        raise HTTPException(409, "附件登记冲突，请刷新后重试") from None
    return {**view(attachment, job), "upload_outcome": "CREATED"}


@router.post("/attachments/{attachment_id}/trash", status_code=204)
def trash_attachment(attachment_id: UUID, db: DB, actor: User):
    attachment, _ = attachment_for(db, actor, attachment_id, include_trashed=True, buyer_only=True)
    project_id = material_project(db, attachment.quotation_version_id)
    lock_materials(db, project_id)
    changed = db.execute(
        update(Attachment)
        .where(Attachment.id == attachment_id, Attachment.trashed_at.is_(None))
        .values(trashed_at=datetime.now(timezone.utc))
    )
    if changed.rowcount:
        attachment_event(db, actor, 'ATTACHMENT_TRASHED', attachment)
        wake_returned_workflow(db, project_id)
    db.commit()


@router.post("/attachments/{attachment_id}/restore", status_code=204)
def restore_attachment(attachment_id: UUID, db: DB, actor: User):
    attachment, _ = attachment_for(db, actor, attachment_id, include_trashed=True, buyer_only=True)
    project_id = material_project(db, attachment.quotation_version_id)
    lock_materials(db, project_id)
    if db.get(AttachmentPurge, attachment_id):
        raise HTTPException(409, "附件正在永久删除")
    restored = db.execute(
        update(Attachment)
        .where(Attachment.id == attachment_id, Attachment.trashed_at.is_not(None))
        .values(trashed_at=None)
    ).rowcount
    if restored:
        attachment_event(db, actor, 'ATTACHMENT_RESTORED', attachment)
        wake_returned_workflow(db, project_id)
        now = datetime.now(timezone.utc)
        db.execute(
            update(ParseJob)
            .where(ParseJob.attachment_id == attachment_id, ParseJob.status.in_(("QUEUED", "SUBMITTED")))
            .values(next_run_at=now, deadline=now + timedelta(minutes=30))
        )
    db.commit()


class AttachmentPurgeRequest(Contract):
    trashed_at: datetime


@router.post("/attachments/{attachment_id}/purge", status_code=202)
def purge_attachment(attachment_id: UUID, body: AttachmentPurgeRequest, db: DB, actor: User):
    attachment, _ = attachment_for(db, actor, attachment_id, include_trashed=True, buyer_only=True)
    project_id = material_project(db, attachment.quotation_version_id)
    lock_materials(db, project_id)
    attachment, job = attachment_for(db, actor, attachment_id, include_trashed=True, buyer_only=True)
    db.refresh(attachment)
    if attachment.trashed_at is None or utc_timestamp(body.trashed_at) != utc_timestamp(attachment.trashed_at):
        raise HTTPException(409, "附件回收状态已变化，请刷新列表")
    reason = reference_reasons(db, project_id, [attachment_id]).get(str(attachment_id))
    if reason:
        raise HTTPException(409, reason)
    pending = db.get(AttachmentPurge, attachment_id)
    if pending is None:
        now = datetime.now(timezone.utc)
        pending = AttachmentPurge(attachment_id=attachment.id, requested_by=actor.name, requested_at=now, next_run_at=now)
        db.add(pending)
        db.flush()
    result = trash_view(attachment, job, pending)
    db.commit()
    return result


@router.post("/attachments/{attachment_id}/retry", status_code=202)
def retry(attachment_id: UUID, db: DB, actor: User):
    attachment, job = attachment_for(db, actor, attachment_id, buyer_only=True)
    lock_materials(db, material_project(db, attachment.quotation_version_id))
    now = datetime.now(timezone.utc)
    result = db.execute(
        update(ParseJob)
        .where(ParseJob.attachment_id == attachment.id, ParseJob.status == "FAILED")
        .values(
            status="QUEUED", next_run_at=now, deadline=now + timedelta(minutes=30),
            lease_token=None, lease_until=None, provider_id=None, attempts=0, error=None,
        )
    )
    if result.rowcount != 1:
        raise HTTPException(409, "只有失败的解析任务可以重试")
    enqueue(db, "documents", "parse", attachment.id)
    attachment_event(db, actor, "ATTACHMENT_RETRIED", attachment)
    db.commit()
    return view(attachment, job)


def original_data(storage, attachment):
    try:
        data = storage.get(attachment.object_key, backend=attachment.storage_backend)
    except StorageConfigurationError as exc:
        raise HTTPException(503, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, "存储中的原件缺失，请在当前报价版本重新上传原文件") from exc
    except Exception as exc:
        raise HTTPException(503, "原件存储暂不可用，请稍后重试") from exc
    if sha256(data).hexdigest() != attachment.sha256:
        raise HTTPException(503, "原件完整性校验失败")
    return data


@router.get("/attachments/{attachment_id}/original")
def original(attachment_id: UUID, db: DB, actor: User, request: Request):
    attachment, _ = attachment_for(db, actor, attachment_id)
    return original_response(attachment, original_data(request.app.state.storage, attachment))


def original_response(attachment, data, *, download=False):
    disposition = "inline" if attachment.media_type == PDF and not download else "attachment"
    return Response(data, media_type=attachment.media_type, headers={
        "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(attachment.name)}",
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
    })
