from datetime import date, datetime
from uuid import UUID

from sqlalchemy import Date, DateTime, ForeignKey, Index, JSON, String, UniqueConstraint, false, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.common.models import Base, Identified


class Supplier(Identified, Base):
    __tablename__ = "supplier"
    __table_args__ = (UniqueConstraint("organization_id", "credit_code", name="uq_supplier_organization_credit"),)

    organization_id: Mapped[UUID] = mapped_column(ForeignKey("organization.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    credit_code: Mapped[str] = mapped_column(String(18))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SupplierQualification(Identified, Base):
    __tablename__ = "supplier_qualification"
    __table_args__ = (UniqueConstraint("supplier_id", "name", "certificate_number", name="uq_supplier_certificate"),)

    supplier_id: Mapped[UUID] = mapped_column(ForeignKey("supplier.id"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    certificate_number: Mapped[str] = mapped_column(String(80))
    issuer: Mapped[str] = mapped_column(String(120))
    valid_from: Mapped[date] = mapped_column(Date())
    valid_until: Mapped[date | None] = mapped_column(Date())
    source: Mapped[str] = mapped_column(String(300))
    version: Mapped[int] = mapped_column(server_default=text("1"))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    document_id: Mapped[UUID | None]
    needs_original: Mapped[bool] = mapped_column(server_default=false())



class SupplierFulfillment(Identified, Base):
    __tablename__ = "supplier_fulfillment"
    __table_args__ = (Index("uq_fulfillment_import", "supplier_id", "import_key", unique=True),)

    import_key: Mapped[str | None] = mapped_column(String(64))

    supplier_id: Mapped[UUID] = mapped_column(ForeignKey("supplier.id"), index=True)
    kind: Mapped[str] = mapped_column(String(24))
    occurred_on: Mapped[date]
    reference: Mapped[str] = mapped_column(String(120))
    source: Mapped[str] = mapped_column(String(300))
    notes: Mapped[str] = mapped_column(String(500))
    recorded_by: Mapped[str] = mapped_column(String(80))
    document_key: Mapped[str | None] = mapped_column(String(180))
    document_sha256: Mapped[str | None] = mapped_column(String(64))
    document_filename: Mapped[str | None] = mapped_column(String(180))


class QualificationDocument(Identified, Base):
    __tablename__ = "qualification_document"

    qualification_id: Mapped[UUID] = mapped_column(ForeignKey("supplier_qualification.id"), index=True)
    filename: Mapped[str] = mapped_column(String(180))
    sha256: Mapped[str] = mapped_column(String(64))
    object_key: Mapped[str] = mapped_column(String(180))


class QualificationHistory(Base):
    __tablename__ = "qualification_history"

    qualification_id: Mapped[UUID] = mapped_column(ForeignKey("supplier_qualification.id"), primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    action: Mapped[str] = mapped_column(String(40))
    actor: Mapped[str] = mapped_column(String(80))
    reason: Mapped[str | None] = mapped_column(String(300))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    before: Mapped[dict] = mapped_column(JSON)
    after: Mapped[dict] = mapped_column(JSON)
