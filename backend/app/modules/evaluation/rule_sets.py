from datetime import date, datetime, timezone
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import Field, StringConstraints, field_validator
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.common.schemas import Contract
from app.core.security import Buyer, User
from app.modules.accounts.project_roles import require_project_role
from app.modules.procurement.models import Project
from app.infra.database import DB
from app.modules.audit.events import record_event
from app.modules.evaluation.models import RuleSetVersion
from app.modules.evaluation.schemas import TieBreaker, Weights
from app.modules.procurement.supplier_models import Supplier, SupplierQualification


router = APIRouter(prefix="/api/v1", tags=["评估规则集"])
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class RuleSetCreate(Contract):
    code: Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True, min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")]
    name: Name
    category: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)] | None = None
    weights: Weights = Field(default_factory=Weights)
    tax_included: bool = True
    tie_breaker: TieBreaker = "SHARED"
    required_qualifications: list[Name] = Field(default_factory=list, max_length=20)

    @field_validator("required_qualifications")
    @classmethod
    def unique(cls, values):
        if len({item.casefold() for item in values}) != len(values):
            raise ValueError("必备资质名称必须唯一")
        return values


def rule_view(row):
    return {"id": row.id, "code": row.code, "name": row.name, "category": row.category, "version": row.version,
            "weights": row.weights, "tax_included": row.tax_included, "tie_breaker": row.tie_breaker,
            "required_qualifications": row.required_qualifications, "published_at": row.published_at,
            "published_by": row.published_by}


@router.get("/rule-sets")
def list_rule_sets(db: DB, actor: Buyer):
    return [rule_view(row) for row in db.scalars(select(RuleSetVersion)
            .where(RuleSetVersion.organization_id == actor.organization_id)
            .order_by(RuleSetVersion.code, RuleSetVersion.version.desc()))]


@router.get("/projects/{project_id}/rule-sets")
def project_rule_sets(project_id: UUID, db: DB, actor: User):
    require_project_role(db, actor, project_id, "buyer")
    project = db.get(Project, project_id)
    return [rule_view(row) for row in db.scalars(select(RuleSetVersion).where(
        RuleSetVersion.organization_id == actor.organization_id, RuleSetVersion.published_at.is_not(None),
        (RuleSetVersion.category.is_(None) | (RuleSetVersion.category == project.category)),
    ).order_by(RuleSetVersion.code, RuleSetVersion.version.desc()))]


@router.post("/rule-sets", status_code=201)
def create_rule_set(body: RuleSetCreate, db: DB, actor: Buyer):
    latest = db.scalar(select(RuleSetVersion.version).where(
        RuleSetVersion.organization_id == actor.organization_id, RuleSetVersion.code == body.code,
    ).order_by(RuleSetVersion.version.desc()).limit(1)) or 0
    row = RuleSetVersion(organization_id=actor.organization_id, version=latest + 1, **body.model_dump())
    db.add(row)
    try:
        db.flush()
        record_event(db, actor, "RULE_CREATED", row.id, detail={"code": row.code, "version": row.version})
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "规则集版本已变化，请重试") from exc
    return rule_view(row)


@router.post("/rule-sets/{rule_id}/publish")
def publish_rule_set(rule_id: UUID, db: DB, actor: Buyer):
    row = db.scalar(select(RuleSetVersion).where(
        RuleSetVersion.id == rule_id, RuleSetVersion.organization_id == actor.organization_id,
    ))
    if row is None:
        raise HTTPException(404, "找不到本组织的规则集")
    result = db.execute(update(RuleSetVersion).where(RuleSetVersion.id == rule_id, RuleSetVersion.published_at.is_(None))
                        .values(published_at=datetime.now(timezone.utc), published_by=actor.name))
    if result.rowcount:
        record_event(db, actor, "RULE_PUBLISHED", row.id, detail={"code": row.code, "version": row.version})
    db.commit()
    return rule_view(row)


def qualifications(db, organization_id, quotes, required, as_of: date):
    supplier_ids = {quote.supplier_id for quote in quotes if quote.supplier_id}
    records = {}
    if required and supplier_ids:
        for row in db.scalars(select(SupplierQualification).join(Supplier).where(
            Supplier.organization_id == organization_id, SupplierQualification.supplier_id.in_(supplier_ids),
        ).order_by(SupplierQualification.id)):
            records.setdefault((row.supplier_id, row.name.casefold()), []).append(row)

    def finding(supplier_id, name):
        certificates = records.get((supplier_id, name.casefold()), [])
        active = [row for row in certificates if row.revoked_at is None]
        valid = any(row.valid_until and row.valid_from <= as_of <= row.valid_until
                    and (not row.needs_original or row.document_id) for row in active)
        missing_original = any(row.needs_original and not row.document_id for row in active)
        unknown = not certificates or missing_original or any(
            row.valid_until is None or row.valid_from > as_of for row in active
        )
        verdict = "PASS" if valid else "UNKNOWN" if unknown else "FAIL"
        reason = ("VALID" if valid else "UNLINKED" if not supplier_id else "MISSING" if not certificates
                  else "MISSING_ORIGINAL" if missing_original else "UNCONFIRMED_DATES" if unknown
                  else "REVOKED" if not active else "EXPIRED")
        return {"name": name, "verdict": verdict, "reason": reason, "certificates": [
            {"id": str(row.id), "number": row.certificate_number, "issuer": row.issuer,
             "source": row.source, "valid_from": row.valid_from.isoformat(),
             "version": row.version, "document_id": str(row.document_id) if row.document_id else None,
             "revoked": row.revoked_at is not None,
             "valid_until": row.valid_until.isoformat() if row.valid_until else None}
            for row in certificates
        ]}

    return {str(quote.versions[-1].id): [finding(quote.supplier_id, name) for name in required] for quote in quotes}
