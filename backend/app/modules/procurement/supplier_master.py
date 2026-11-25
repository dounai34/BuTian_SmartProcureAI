from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import StringConstraints, field_validator, model_validator
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from app.common.schemas import Contract
from app.core.security import Buyer, User
from app.infra.database import DB
from app.modules.audit.events import record_event
from app.modules.accounts.project_roles import require_resource_role
from app.modules.procurement.models import Project, ProjectMember, Quotation
from app.modules.procurement.supplier_models import Supplier, SupplierQualification


router = APIRouter(prefix="/api/v1", tags=["供应商主数据"])
CREDIT_ALPHABET = "0123456789ABCDEFGHJKLMNPQRTUWXY"
CREDIT_WEIGHTS = (1, 3, 9, 27, 19, 26, 16, 17, 20, 29, 25, 13, 8, 24, 10, 30, 28)


class SupplierCreate(Contract):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    credit_code: Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True, min_length=18, max_length=18)]

    @field_validator("credit_code")
    @classmethod
    def checksum(cls, code):
        if any(char not in CREDIT_ALPHABET for char in code):
            raise ValueError("统一社会信用代码包含无效字符")
        total = sum(CREDIT_ALPHABET.index(char) * weight for char, weight in zip(code[:-1], CREDIT_WEIGHTS))
        if CREDIT_ALPHABET[(-total) % 31] != code[-1]:
            raise ValueError("统一社会信用代码校验位不正确")
        return code


class QualificationCreate(Contract):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    certificate_number: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    issuer: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    source: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
    valid_from: date
    valid_until: date | None = None

    @model_validator(mode="after")
    def dates(self):
        if self.valid_until and self.valid_until < self.valid_from:
            raise ValueError("失效日不得早于生效日")
        return self


class SupplierLink(Contract):
    supplier_id: UUID


def supplier_for(db, actor, supplier_id):
    row = db.scalar(select(Supplier).where(Supplier.id == supplier_id, Supplier.organization_id == actor.organization_id))
    if row is None:
        raise HTTPException(404, "找不到本组织供应商")
    return row


def view(row):
    return {"id": row.id, "name": row.name, "credit_code": row.credit_code}


def save(db, actor, action, resource, *, detail=None):
    try:
        db.flush()
        record_event(db, actor, action, resource.id, detail=detail)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "该统一社会信用代码或资质记录已存在") from exc


@router.get("/supplier-master")
def suppliers(db: DB, actor: User):
    can_buy = db.scalar(select(Project.id).join(ProjectMember).where(
        Project.organization_id == actor.organization_id, Project.trashed_at.is_(None),
        ProjectMember.principal == actor.name, func.coalesce(ProjectMember.role, actor.role) == 'buyer',
    ).limit(1))
    if actor.role != 'buyer' and not can_buy:
        raise HTTPException(403, '需要采购人员权限')
    return [view(row) for row in db.scalars(
        select(Supplier).where(Supplier.organization_id == actor.organization_id).order_by(Supplier.name, Supplier.id)
    )]


@router.post("/supplier-master", status_code=201)
def create_supplier(body: SupplierCreate, db: DB, actor: Buyer):
    row = Supplier(**body.model_dump(), organization_id=actor.organization_id)
    db.add(row)
    save(db, actor, 'SUPPLIER_CREATED', row)
    return view(row)


@router.get("/supplier-master/{supplier_id}/qualifications")
def list_qualifications(supplier_id: UUID, db: DB, actor: Buyer):
    supplier_for(db, actor, supplier_id)
    return [qualification_view(row) for row in db.scalars(
        select(SupplierQualification).where(SupplierQualification.supplier_id == supplier_id)
        .order_by(SupplierQualification.valid_from.desc(), SupplierQualification.id)
    )]


def qualification_view(row):
    return {"id": row.id, **QualificationCreate.model_validate(row).model_dump(),
            'version': row.version, 'revoked_at': row.revoked_at, 'document_id': row.document_id,
            'needs_original': row.needs_original and row.document_id is None}


@router.post("/supplier-master/{supplier_id}/qualifications", status_code=201)
def add_qualification(supplier_id: UUID, body: QualificationCreate, db: DB, actor: Buyer):
    supplier_for(db, actor, supplier_id)
    row = SupplierQualification(supplier_id=supplier_id, **body.model_dump())
    db.add(row)
    save(db, actor, 'QUALIFICATION_ADDED', row, detail={'supplier_id': str(supplier_id), 'name': row.name})
    return qualification_view(row)


@router.post("/quotations/{quotation_id}/supplier", status_code=204)
def bind_supplier(quotation_id: UUID, body: SupplierLink, db: DB, actor: User):
    require_resource_role(db, actor, Quotation, quotation_id, "buyer")
    supplier_for(db, actor, body.supplier_id)
    quotation = db.get(Quotation, quotation_id, with_for_update=True)
    if quotation.supplier_id is not None and quotation.supplier_id != body.supplier_id:
        raise HTTPException(409, "该报价已关联供应商")
    other = db.scalar(select(Quotation.id).where(Quotation.project_id == quotation.project_id,
                                                 Quotation.supplier_id == body.supplier_id,
                                                 Quotation.id != quotation_id))
    if other:
        raise HTTPException(409, "该供应商已在此项目登记报价")
    if quotation.supplier_id == body.supplier_id:
        return
    try:
        result = db.execute(update(Quotation).where(Quotation.id == quotation_id, Quotation.supplier_id.is_(None))
                            .values(supplier_id=body.supplier_id))
        if not result.rowcount:
            raise HTTPException(409, "报价关联已变更，请刷新")
        record_event(db, actor, 'SUPPLIER_LINKED', quotation.id, project_id=quotation.project_id,
                     detail={'supplier_id': str(body.supplier_id)})
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "该供应商已在此项目登记报价") from exc
