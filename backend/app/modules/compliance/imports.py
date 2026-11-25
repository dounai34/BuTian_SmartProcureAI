from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.core.security import Buyer
from app.infra.database import DB
from app.infra.evidence_files import download_pdf, pdf_upload, store_pdf
from app.modules.audit.events import record_event
from app.modules.compliance.import_models import PolicyImport
from app.modules.documents.upload import QuotationUpload
from app.modules.operations.queue import enqueue


router = APIRouter(prefix="/api/v1/organization/policy-imports", tags=["制度 PDF 导入"])
PREFIX = "smartprocure/policies/"


def view(row, *, excerpts=False):
    return {**{key: getattr(row, key) for key in ("id", "filename", "status", "error", "created_at")},
            **({"excerpts": row.excerpts or []} if excerpts else {})}


def item(db, actor, identifier):
    row = db.scalar(select(PolicyImport).where(
        PolicyImport.id == identifier, PolicyImport.organization_id == actor.organization_id,
    ))
    if not row:
        raise HTTPException(404, "找不到制度导入记录")
    return row


@router.get("")
def list_imports(db: DB, actor: Buyer):
    return [view(row) for row in db.scalars(select(PolicyImport).where(
        PolicyImport.organization_id == actor.organization_id,
    ).order_by(PolicyImport.created_at.desc()).limit(50))]


@router.post("", status_code=202)
def create_import(request: Request, db: DB, actor: Buyer, file: QuotationUpload):
    name, data, digest = pdf_upload(file)
    statement = select(PolicyImport).where(PolicyImport.organization_id == actor.organization_id, PolicyImport.sha256 == digest)
    found = db.scalar(statement)
    if found:
        return view(found)
    key = f"{actor.organization_id}/{digest}.pdf"
    store_pdf(request.app.state.storage, PREFIX, key, data)
    now = datetime.now(timezone.utc)
    row = PolicyImport(organization_id=actor.organization_id, filename=name, sha256=digest, object_key=key,
                       created_at=now, created_by=actor.name, status="QUEUED", next_run_at=now,
                       deadline=now + timedelta(minutes=30))
    db.add(row)
    try:
        db.flush()
        record_event(db, actor, "POLICY_IMPORT_CREATED", row.id)
        enqueue(db, "documents", "policy-import", row.id)
        db.commit()
    except IntegrityError:
        db.rollback()
        found = db.scalar(statement)
        if found:
            return view(found)
        raise
    return view(row)


@router.get("/{import_id}")
def detail(import_id: UUID, db: DB, actor: Buyer):
    return view(item(db, actor, import_id), excerpts=True)


@router.get("/{import_id}/original")
def original(import_id: UUID, request: Request, db: DB, actor: Buyer):
    row = item(db, actor, import_id)
    return download_pdf(request.app.state.storage, PREFIX, row.object_key, row.sha256, row.filename)


@router.post("/{import_id}/retry", status_code=202)
def retry(import_id: UUID, db: DB, actor: Buyer):
    row = item(db, actor, import_id)
    now = datetime.now(timezone.utc)
    count = db.execute(update(PolicyImport).where(PolicyImport.id == row.id, PolicyImport.status == "FAILED").values(
        status="QUEUED", error=None, attempts=0, provider_id=None, next_run_at=now, deadline=now + timedelta(minutes=30),
    )).rowcount
    if count != 1:
        raise HTTPException(409, "只有失败的导入任务可以重试")
    enqueue(db, "documents", "policy-import", row.id)
    record_event(db, actor, "POLICY_IMPORT_RETRIED", row.id)
    db.commit()
    return view(row)
