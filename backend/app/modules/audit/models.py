from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Index, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from app.common.models import Base, Identified


class AuditEvent(Identified, Base):
    __tablename__ = "audit_event"
    __table_args__ = (Index("ix_audit_project_timeline", "project_id", "occurred_at", "id"),)

    project_id: Mapped[UUID] = mapped_column(ForeignKey("procurement_project.id"))
    task_id: Mapped[UUID] = mapped_column(ForeignKey("approval_task.id"), index=True)
    actor: Mapped[str] = mapped_column(String(80))
    action: Mapped[str] = mapped_column(String(32))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    detail: Mapped[dict] = mapped_column(JSON)



class ProcurementEvent(Identified, Base):
    __tablename__ = "procurement_event"
    __table_args__ = (
        Index("ix_procurement_event_project_time", "project_id", "occurred_at"),
        Index("ix_procurement_event_org_time", "organization_id", "occurred_at"),
    )

    organization_id: Mapped[UUID] = mapped_column(ForeignKey("organization.id"))
    project_id: Mapped[UUID | None] = mapped_column(ForeignKey("procurement_project.id"))
    actor: Mapped[str] = mapped_column(String(80))
    action: Mapped[str] = mapped_column(String(40))
    resource_id: Mapped[UUID]
    request_id: Mapped[str | None] = mapped_column(String(32))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    detail: Mapped[dict] = mapped_column(JSON)
