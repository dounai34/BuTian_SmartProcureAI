from datetime import date, datetime, timezone
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from pydantic import Field, StringConstraints
from sqlalchemy import select, update

from app.common.schemas import Contract
from app.core.security import Buyer
from app.infra.database import DB
from app.infra.idempotency import once
from app.infra.evidence_files import download_pdf, pdf_upload, store_pdf
from app.modules.accounts.organizations import Organization
from app.modules.audit.events import record_event
from app.modules.documents.upload import QuotationUpload
from app.modules.procurement.supplier_master import qualification_view, supplier_for
from app.modules.procurement.supplier_models import QualificationDocument, QualificationHistory, SupplierQualification


router = APIRouter(prefix="/api/v1", tags=["供应商资质维护"])
PREFIX = "smartprocure/qualifications/"
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]


class Change(Contract):
    version: int = Field(ge=1)
    reason: Reason


class Renewal(Change):
    valid_from: date
    valid_until: date


def qualification(db, actor, supplier_id, qualification_id):
    supplier_for(db, actor, supplier_id)
    row = db.scalar(select(SupplierQualification).where(
        SupplierQualification.supplier_id == supplier_id, SupplierQualification.id == qualification_id,
    ))
    if row is None:
        raise HTTPException(404, "找不到供应商资质")
    return row


def change(db, actor, row, version, action, *, reason=None, **values):
    db.get(Organization, actor.organization_id, with_for_update=True)
    before = qualification_view(row)
    result = db.execute(update(SupplierQualification).where(
        SupplierQualification.id == row.id, SupplierQualification.version == version,
        SupplierQualification.revoked_at.is_(None),
    ).values(version=version + 1, **values))
    if not result.rowcount:
        raise HTTPException(409, "资质已变更或作废，请刷新")
    db.refresh(row)
    db.add(QualificationHistory(qualification_id=row.id, version=row.version, action=action, actor=actor.name,
                              reason=reason, occurred_at=datetime.now(timezone.utc),
                              before=jsonable_encoder(before), after=jsonable_encoder(qualification_view(row))))
    record_event(db, actor, action, row.id, detail={"supplier_id": str(row.supplier_id), "version": row.version})
    db.commit()
    return qualification_view(row)


base = "/supplier-master/{supplier_id}/qualifications/{qualification_id}"


@router.post(base + "/original")
def upload_original(supplier_id: UUID, qualification_id: UUID, request: Request, db: DB, actor: Buyer, file: QuotationUpload):
    row = qualification(db, actor, supplier_id, qualification_id)
    if row.revoked_at:
        raise HTTPException(409, "作废资质不能上传原件")
    filename, data, digest = pdf_upload(file)
    key = f"{actor.organization_id}/{row.id}/{digest}.pdf"
    existing = db.get(QualificationDocument, row.document_id) if row.document_id else None
    if existing and existing.sha256 == digest:
        return qualification_view(row)
    if row.needs_original:
        renewal = db.scalar(select(QualificationHistory).where(
            QualificationHistory.qualification_id == row.id, QualificationHistory.action == "QUALIFICATION_RENEWED",
        ).order_by(QualificationHistory.version.desc()).limit(1))
        prior_id = renewal.before.get("document_id") if renewal else None
        prior = db.get(QualificationDocument, UUID(prior_id)) if prior_id else None
        if prior and prior.sha256 == digest:
            raise HTTPException(409, "请上传续期后的资质原件")
    store_pdf(request.app.state.storage, PREFIX, key, data)
    doc = QualificationDocument(qualification_id=row.id, filename=filename, sha256=digest, object_key=key)
    db.add(doc)
    db.flush()
    return change(db, actor, row, row.version, "QUALIFICATION_FILE_ADDED", document_id=doc.id)


@router.post(base + "/renew")
def renew(supplier_id: UUID, qualification_id: UUID, body: Renewal, request: Request, db: DB, actor: Buyer):
    supplier_for(db, actor, supplier_id)
    return once(db, actor, request, body, lambda tx: renew_qualification(tx, actor, supplier_id, qualification_id, body))


def renew_qualification(db, actor, supplier_id, qualification_id, body):
    row = qualification(db, actor, supplier_id, qualification_id)
    if body.valid_from < row.valid_from or body.valid_until < body.valid_from or (row.valid_until and body.valid_until <= row.valid_until):
        raise HTTPException(422, "续期有效期必须有效且晚于原到期日")
    # Keep the previous evidence in history; the new period needs a new original.
    return change(db, actor, row, body.version, "QUALIFICATION_RENEWED", reason=body.reason,
                  valid_from=body.valid_from, valid_until=body.valid_until, document_id=None, needs_original=True)


@router.post(base + "/revoke")
def revoke(supplier_id: UUID, qualification_id: UUID, body: Change, request: Request, db: DB, actor: Buyer):
    supplier_for(db, actor, supplier_id)
    return once(db, actor, request, body, lambda tx: change(
        tx, actor, qualification(tx, actor, supplier_id, qualification_id), body.version,
        "QUALIFICATION_REVOKED", reason=body.reason, revoked_at=datetime.now(timezone.utc),
    ))


@router.get(base + "/history")
def history(supplier_id: UUID, qualification_id: UUID, db: DB, actor: Buyer):
    qualification(db, actor, supplier_id, qualification_id)
    return [{"version": row.version, "action": row.action, "actor": row.actor, "reason": row.reason,
             "before": row.before, "after": row.after, "occurred_at": row.occurred_at}
            for row in db.scalars(select(QualificationHistory).where(QualificationHistory.qualification_id == qualification_id)
                                     .order_by(QualificationHistory.version.desc()))]


@router.get(base + "/originals/{document_id}")
def original(supplier_id: UUID, qualification_id: UUID, document_id: UUID, request: Request, db: DB, actor: Buyer):
    qualification(db, actor, supplier_id, qualification_id)
    doc = db.get(QualificationDocument, document_id)
    if not doc or doc.qualification_id != qualification_id:
        raise HTTPException(404, "找不到资质原件")
    return download_pdf(request.app.state.storage, PREFIX, doc.object_key, doc.sha256, doc.filename)
