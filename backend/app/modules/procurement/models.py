from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    CheckConstraint, DateTime, ForeignKey, Index, JSON, Numeric, String, Text,
    UniqueConstraint, func, text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship


from app.common.models import Base, Identified
from app.modules.accounts.organizations import DEFAULT_ORGANIZATION_SQL
from app.modules.documents.import_models import PdfImportFields


class Project(Identified, Base):
    __tablename__ = "procurement_project"

    organization_id: Mapped[UUID] = mapped_column(index=True, server_default=text("'" + DEFAULT_ORGANIZATION_SQL + "'"))
    name: Mapped[str] = mapped_column(String(120))
    category: Mapped[str] = mapped_column(String(80))
    settings_revision: Mapped[int] = mapped_column(server_default="1")
    category_revision: Mapped[int] = mapped_column(server_default="1")
    trashed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    approver_principal: Mapped[str | None] = mapped_column(String(80))
    approval_route: Mapped[list[list[str]] | None] = mapped_column(JSON(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    members: Mapped[list["ProjectMember"]] = relationship()


class ProjectMember(Base):
    __tablename__ = "project_member"

    project_id: Mapped[UUID] = mapped_column(ForeignKey("procurement_project.id"), primary_key=True)
    principal: Mapped[str] = mapped_column(String(80), primary_key=True, index=True)
    role: Mapped[str | None] = mapped_column(String(16))


class ProjectPurge(Base):
    __tablename__ = "project_purge"

    project_id: Mapped[UUID] = mapped_column(ForeignKey("procurement_project.id"), primary_key=True)
    requested_by: Mapped[str] = mapped_column(String(80))
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    automatic: Mapped[bool]
    next_run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    lease_token: Mapped[UUID | None]
    attempts: Mapped[int] = mapped_column(default=0, server_default="0")
    resources: Mapped[list[dict] | None] = mapped_column(JSON(none_as_null=True))


class RequirementImport(PdfImportFields, Identified, Base):
    __tablename__ = "requirement_import"
    __table_args__ = (UniqueConstraint("project_id", "sha256", name="uq_requirement_import_content"),)

    project_id: Mapped[UUID] = mapped_column(ForeignKey("procurement_project.id"), index=True)


class RequirementVersion(Identified, Base):
    __tablename__ = "requirement_version"
    __table_args__ = (UniqueConstraint("project_id", "version", name="uq_requirement_version"),)

    project_id: Mapped[UUID] = mapped_column(ForeignKey("procurement_project.id"))
    version: Mapped[int]
    due_date: Mapped[date]
    constraints: Mapped[dict | None] = mapped_column(JSON)
    due_date_source: Mapped[dict | None] = mapped_column(JSON)
    published_by: Mapped[str | None] = mapped_column(String(80))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    draft_revision: Mapped[int] = mapped_column(server_default="1")
    copied_from_version: Mapped[int | None]
    items: Mapped[list["RequirementItem"]] = relationship(
        order_by="RequirementItem.position", lazy="selectin", cascade="all, delete-orphan",
    )


class RequirementItem(Identified, Base):
    __tablename__ = "requirement_item"
    __table_args__ = (
        UniqueConstraint("requirement_version_id", "position", name="uq_requirement_item_position"),
        CheckConstraint("quantity > 0", name="ck_requirement_quantity_positive"),
    )

    requirement_version_id: Mapped[UUID] = mapped_column(ForeignKey("requirement_version.id"))
    position: Mapped[int]
    title: Mapped[str] = mapped_column(String(120))
    specification: Mapped[str] = mapped_column(Text)
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 3))
    unit: Mapped[str] = mapped_column(String(24))
    required: Mapped[bool]
    technical_criterion: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    source_refs: Mapped[list[dict] | None] = mapped_column(JSON)


class Quotation(Identified, Base):
    __tablename__ = "quotation"
    __table_args__ = (
        UniqueConstraint("project_id", "supplier_name", name="uq_project_supplier_name"),
        Index("uq_quotation_project_supplier", "project_id", "supplier_id", unique=True),
    )

    project_id: Mapped[UUID] = mapped_column(ForeignKey("procurement_project.id"))
    supplier_name: Mapped[str] = mapped_column(String(120))
    supplier_id: Mapped[UUID | None] = mapped_column(index=True)
    voided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    voided_by: Mapped[str | None] = mapped_column(String(80))
    void_reason: Mapped[str | None] = mapped_column(String(1000))
    versions: Mapped[list["QuotationVersion"]] = relationship(order_by="QuotationVersion.version", lazy="selectin")


class QuotationVersion(Identified, Base):
    __tablename__ = "quotation_version"
    __table_args__ = (
        UniqueConstraint("quotation_id", "version", name="uq_quotation_version"),
        CheckConstraint("amount >= 0", name="ck_quotation_amount_nonnegative"),
    )

    quotation_id: Mapped[UUID] = mapped_column(ForeignKey("quotation.id"))
    version: Mapped[int]
    amount: Mapped[Decimal] = mapped_column(Numeric(16, 2))
    tax_included: Mapped[bool]
    delivery_days: Mapped[int]
    created_by: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
