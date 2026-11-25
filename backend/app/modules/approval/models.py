from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, JSON, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.common.models import Base, Identified


class ApprovalTask(Identified, Base):
    __tablename__ = "approval_task"
    __table_args__ = (
        CheckConstraint("status IN ('PENDING', 'APPROVED', 'REJECTED', 'RETURNED', 'WITHDRAWN')", name="ck_approval_status"),
        Index("uq_project_pending_approval", "project_id", unique=True,
              postgresql_where=text("status = 'PENDING'"), sqlite_where=text("status = 'PENDING'")),
    )

    project_id: Mapped[UUID] = mapped_column(ForeignKey("procurement_project.id"), index=True)
    evaluation_run_id: Mapped[UUID] = mapped_column(ForeignKey("evaluation_run.id"))
    risk_run_id: Mapped[UUID] = mapped_column(ForeignKey("risk_review_run.id"))
    quotation_version_id: Mapped[UUID] = mapped_column(ForeignKey("quotation_version.id"))
    status: Mapped[str] = mapped_column(String(16))
    version: Mapped[int]
    submitted_by: Mapped[str] = mapped_column(String(80))
    approver: Mapped[str] = mapped_column(String(80), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    snapshot_hash: Mapped[str] = mapped_column(String(64))
    snapshot: Mapped[dict] = mapped_column(JSON)
    workflow_status: Mapped[str | None] = mapped_column(String(16), index=True)
    workflow_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ApprovalReviewer(Base):
    __tablename__ = "approval_reviewer"
    __table_args__ = (
        CheckConstraint("outcome IN ('APPROVE', 'REJECT', 'RETURN')", name="ck_reviewer_outcome"),
        CheckConstraint("step >= 1", name="ck_reviewer_step"),
    )

    task_id: Mapped[UUID] = mapped_column(ForeignKey("approval_task.id"), primary_key=True)
    principal: Mapped[str] = mapped_column(String(80), primary_key=True, index=True)
    step: Mapped[int]
    outcome: Mapped[str | None] = mapped_column(String(16))
    reason: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ApprovalDecision(Base):
    __tablename__ = "approval_decision"
    __table_args__ = (CheckConstraint("outcome IN ('APPROVE', 'REJECT', 'RETURN', 'WITHDRAW')", name="ck_approval_outcome"),)

    task_id: Mapped[UUID] = mapped_column(ForeignKey("approval_task.id"), primary_key=True)
    outcome: Mapped[str] = mapped_column(String(16))
    actor: Mapped[str] = mapped_column(String(80))
    reason: Mapped[str] = mapped_column(Text)
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Report(Identified, Base):
    __tablename__ = "procurement_report"

    task_id: Mapped[UUID] = mapped_column(ForeignKey("approval_decision.task_id"), unique=True)
    template_version: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text)
    object_key: Mapped[str | None] = mapped_column(String(160))
    content_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
