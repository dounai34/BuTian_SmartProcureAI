import re
from datetime import date, datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.core.security import User
from app.infra.database import DB
from app.infra.evidence_files import download_pdf, pdf_upload, store_pdf
from app.modules.accounts.project_roles import require_project_role
from app.modules.audit.events import record_event
from app.modules.documents.upload import QuotationUpload
from app.modules.documents.materials import lock_materials
from app.modules.operations.queue import enqueue
from app.modules.procurement.models import RequirementImport
from app.modules.procurement.requirement_suggestions import SuggestRequest, generate_suggestions


PREFIX = "smartprocure/requirements/"
router = APIRouter(prefix="/api/v1/projects/{project_id}/requirement-imports", tags=["需求书导入"])
QUANTITY = re.compile(r"数量[：:]\s*(\d{1,11}(?:\.\d{1,3})?)\s*([\u4e00-\u9fffA-Za-z]{1,12})?")
UNIT = re.compile(r"单位[：:]\s*([\u4e00-\u9fffA-Za-z]{1,12})")
DUE = re.compile(r"(?:交付截止(?:日期)?|交付期限)[：:]\s*(\d{4})[年./-](\d{1,2})[月./-](\d{1,2})")
KIND = re.compile(r"(?:约束|性质|类型)[：:]\s*(强制|必选|可选)")


def draft_candidates(excerpts):
    candidates, dates = [], {}
    for span in excerpts:
        value = span["text"]
        for year, month, day in DUE.findall(value):
            try:
                dates.setdefault(date(int(year), int(month), int(day)), span['id'])
            except ValueError:
                continue
        quantity = QUANTITY.search(value)
        unit = UNIT.search(value)
        kind = KIND.search(value)
        title = value.splitlines()[0].strip()
        candidates.append({
            "id": span["id"], "page": span["page"], "title": title[:45],
            "specification": value[:2000], "quantity": quantity[1] if quantity else None,
            "unit": unit[1] if unit else quantity[2] if quantity else None,
            "required": kind[1] != "可选" if kind else None,
        })
    due_date = next(iter(dates)) if len(dates) == 1 else None
    return {"candidates": candidates, "suggested_due_date": due_date, "due_date_excerpt_id": dates.get(due_date)}


def view(row):
    return {key: getattr(row, key) for key in ("id", "filename", "status", "error", "created_at")}


def scoped_import(db, project_id, import_id):
    row = db.scalar(select(RequirementImport).where(
        RequirementImport.id == import_id, RequirementImport.project_id == project_id,
    ))
    if row is None:
        raise HTTPException(404, "找不到本项目的需求书")
    return row


@router.get("")
def list_imports(project_id: UUID, db: DB, actor: User):
    require_project_role(db, actor, project_id, "buyer", "requester")
    return [view(row) for row in db.scalars(
        select(RequirementImport).where(RequirementImport.project_id == project_id)
        .order_by(RequirementImport.created_at.desc(), RequirementImport.id.desc()).limit(50)
    )]


@router.post("", status_code=202)
def create_import(project_id: UUID, request: Request, db: DB, actor: User, file: QuotationUpload):
    require_project_role(db, actor, project_id, "buyer", "requester")
    name, content, digest = pdf_upload(file)
    lock_materials(db, project_id)
    lookup = select(RequirementImport).where(
        RequirementImport.project_id == project_id, RequirementImport.sha256 == digest,
    )
    existing = db.scalar(lookup)
    if existing:
        return view(existing)
    key = f"{actor.organization_id}/{project_id}/{digest}.pdf"
    store_pdf(request.app.state.storage, PREFIX, key, content)
    now = datetime.now(timezone.utc)
    row = RequirementImport(project_id=project_id, filename=name, sha256=digest, object_key=key,
                            created_at=now, created_by=actor.name, status="QUEUED", next_run_at=now,
                            deadline=now + timedelta(minutes=30))
    db.add(row)
    try:
        db.flush()
        record_event(db, actor, "REQUIREMENT_IMPORT_CREATED", row.id, project_id=project_id)
        enqueue(db, "documents", "requirement-import", row.id)
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(lookup)
        if existing is None:
            raise
        return view(existing)
    return view(row)


@router.get("/{import_id}")
def detail(project_id: UUID, import_id: UUID, db: DB, actor: User):
    require_project_role(db, actor, project_id, "buyer", "requester")
    row = scoped_import(db, project_id, import_id)
    return {**view(row), **draft_candidates(row.excerpts or [])}


@router.post("/{import_id}/suggest")
def suggest(project_id: UUID, import_id: UUID, body: SuggestRequest, db: DB, actor: User):
    require_project_role(db, actor, project_id, "buyer", "requester")
    row = scoped_import(db, project_id, import_id)
    if row.status != "READY":
        raise HTTPException(409, "请等待需求书解析完成")
    requested = {str(identifier) for identifier in body.excerpt_ids}
    excerpts = [span for span in row.excerpts or [] if span["id"] in requested]
    if len(excerpts) != len(requested):
        raise HTTPException(422, "只能处理所选需求书的摘录")
    db.rollback()
    return {"items": generate_suggestions(excerpts)}


@router.get("/{import_id}/original")
def original(project_id: UUID, import_id: UUID, request: Request, db: DB, actor: User):
    require_project_role(db, actor, project_id, "buyer", "requester", "approver", "auditor")
    row = scoped_import(db, project_id, import_id)
    return download_pdf(request.app.state.storage, PREFIX, row.object_key, row.sha256, row.filename)


@router.post("/{import_id}/retry", status_code=202)
def retry(project_id: UUID, import_id: UUID, db: DB, actor: User):
    require_project_role(db, actor, project_id, "buyer", "requester")
    lock_materials(db, project_id)
    row = scoped_import(db, project_id, import_id)
    now = datetime.now(timezone.utc)
    changed = db.scalar(update(RequirementImport)
                        .where(RequirementImport.id == row.id, RequirementImport.status == "FAILED")
                        .values(status="QUEUED", next_run_at=now, deadline=now + timedelta(minutes=30),
                                attempts=0, provider_id=None, error=None)
                        .returning(RequirementImport.id))
    if changed is None:
        raise HTTPException(409, "只有失败的需求书可以重试")
    enqueue(db, "documents", "requirement-import", row.id)
    record_event(db, actor, "REQUIREMENT_IMPORT_RETRIED", row.id, project_id=project_id)
    db.commit()
    return view(row)
