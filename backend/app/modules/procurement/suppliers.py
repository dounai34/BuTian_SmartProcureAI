from fastapi import APIRouter
from sqlalchemy import func, select

from app.core.security import Buyer
from app.infra.database import DB
from app.modules.procurement.models import Project, ProjectMember, Quotation, QuotationVersion


router = APIRouter(prefix="/api/v1", tags=["供应商档案"])


@router.get("/suppliers")
def supplier_directory(db: DB, actor: Buyer, name: str | None = None):
    visible = (
        select(Quotation.id, Quotation.supplier_id, Quotation.supplier_name, Project.id.label("project_id"),
               Project.name.label("project_name"))
        .join(Project, Project.id == Quotation.project_id)
        .join(ProjectMember, ProjectMember.project_id == Project.id)
        .where(ProjectMember.principal == actor.name, Project.organization_id == actor.organization_id, Project.trashed_at.is_(None))
    ).subquery()
    if name is None:
        return [
            {"name": supplier, "project_count": count}
            for supplier, count in db.execute(
                select(visible.c.supplier_name, func.count()).group_by(visible.c.supplier_name)
                .order_by(visible.c.supplier_name).limit(200)
            )
        ]
    rows = db.execute(
        select(visible.c.project_id, visible.c.project_name, visible.c.id.label("quotation_id"), visible.c.supplier_id,
               QuotationVersion.id.label("quotation_version_id"),
               QuotationVersion.version, QuotationVersion.amount, QuotationVersion.tax_included,
               QuotationVersion.delivery_days, QuotationVersion.created_at)
        .join(QuotationVersion, QuotationVersion.quotation_id == visible.c.id)
        .where(visible.c.supplier_name == name)
        .order_by(QuotationVersion.created_at.desc(), QuotationVersion.id).limit(100)
    ).mappings()
    return [{**row, "amount": str(row["amount"])} for row in rows]
