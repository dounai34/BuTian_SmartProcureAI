from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, JSON, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.common.models import Base, Identified


class EvaluationRun(Identified, Base):
    __tablename__ = "evaluation_run"

    project_id: Mapped[UUID] = mapped_column(ForeignKey("procurement_project.id"), index=True)
    parent_run_id: Mapped[UUID | None] = mapped_column(ForeignKey("evaluation_run.id"))
    created_by: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    snapshot_hash: Mapped[str] = mapped_column(String(64))
    snapshot: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(16), index=True)
    lease_token: Mapped[UUID | None]
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(default=0)
    result: Mapped[dict | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(String(300))



class RuleSetVersion(Identified, Base):
    __tablename__ = "rule_set_version"
    __table_args__ = (UniqueConstraint("organization_id", "code", "version", name="uq_rule_set_revision"),)

    organization_id: Mapped[UUID] = mapped_column(ForeignKey("organization.id"), index=True)
    code: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(100))
    version: Mapped[int]
    category: Mapped[str | None] = mapped_column(String(80))
    weights: Mapped[dict] = mapped_column(JSON)
    tie_breaker: Mapped[str] = mapped_column(String(12), server_default="SHARED")
    tax_included: Mapped[bool]
    required_qualifications: Mapped[list[str]] = mapped_column(JSON)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    published_by: Mapped[str | None] = mapped_column(String(80))
