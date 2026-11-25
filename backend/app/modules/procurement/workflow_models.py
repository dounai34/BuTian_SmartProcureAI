from datetime import date, datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, JSON, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.common.models import Base, Identified


class GapTask(Identified, Base):
    __tablename__ = "gap_task"
    __table_args__ = (UniqueConstraint("project_id", "gap_key", name="uq_project_gap_task"),)

    project_id: Mapped[UUID] = mapped_column(ForeignKey("procurement_project.id"), index=True)
    gap_key: Mapped[str] = mapped_column(String(64))
    gap: Mapped[dict] = mapped_column(JSON)
    assignee: Mapped[str] = mapped_column(String(80))
    due_on: Mapped[date]
    status: Mapped[str] = mapped_column(String(16))
    version: Mapped[int]
    history: Mapped[list[dict]] = mapped_column(JSON)


class ProjectWorkflow(Identified, Base):
    __tablename__ = "project_workflow"

    project_id: Mapped[UUID] = mapped_column(ForeignKey("procurement_project.id"), unique=True)
    operator: Mapped[str] = mapped_column(String(80))
    stage: Mapped[str] = mapped_column(String(24))
    note: Mapped[str] = mapped_column(String(300))
    settings: Mapped[dict] = mapped_column(JSON)
    evaluation_run_id: Mapped[UUID | None] = mapped_column(ForeignKey("evaluation_run.id"))
    risk_run_id: Mapped[UUID | None] = mapped_column(ForeignKey("risk_review_run.id"))
    approval_task_id: Mapped[UUID | None] = mapped_column(ForeignKey("approval_task.id"))
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ProjectWorkflowRevision(Identified, Base):
    __tablename__ = "project_workflow_revision"

    project_id: Mapped[UUID] = mapped_column(ForeignKey("procurement_project.id"), index=True)
    archived_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    archived_by: Mapped[str] = mapped_column(String(80))
    restart_stage: Mapped[str] = mapped_column(String(12))
    snapshot: Mapped[dict] = mapped_column(JSON)
