from uuid import UUID

from sqlalchemy import ForeignKey, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.common.models import Base, Identified


from app.modules.documents.import_models import PdfImportFields


class PolicyImport(PdfImportFields, Identified, Base):
    __tablename__ = "policy_import"
    __table_args__ = (UniqueConstraint("organization_id", "sha256", name="uq_policy_import_content"),)

    organization_id: Mapped[UUID] = mapped_column(ForeignKey("organization.id"), index=True)
