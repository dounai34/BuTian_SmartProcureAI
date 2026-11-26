from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, JSON, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.common.models import Base, Identified


class Attachment(Identified, Base):
    __tablename__ = "quotation_attachment"
    __table_args__ = (UniqueConstraint("quotation_version_id", "sha256", name="uq_attachment_content"),)

    quotation_version_id: Mapped[UUID] = mapped_column(ForeignKey("quotation_version.id"))
    name: Mapped[str] = mapped_column(String(180))
    media_type: Mapped[str] = mapped_column(String(100))
    purpose: Mapped[str | None] = mapped_column(String(12))
    size: Mapped[int]
    sha256: Mapped[str] = mapped_column(String(64))
    object_key: Mapped[str] = mapped_column(String(160))
    storage_backend: Mapped[str] = mapped_column(String(16), server_default="legacy")
    trashed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AttachmentPurge(Base):
    __tablename__ = "attachment_purge"

    attachment_id: Mapped[UUID] = mapped_column(ForeignKey("quotation_attachment.id"), primary_key=True)
    requested_by: Mapped[str] = mapped_column(String(80))
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    next_run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    attempts: Mapped[int] = mapped_column(default=0, server_default="0")



class ParseJob(Base):
    __tablename__ = "parse_job"

    attachment_id: Mapped[UUID] = mapped_column(ForeignKey("quotation_attachment.id"), primary_key=True)
    status: Mapped[str] = mapped_column(String(24))
    next_run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[UUID | None]
    provider_id: Mapped[str | None] = mapped_column(String(120))
    attempts: Mapped[int] = mapped_column(default=0)
    error: Mapped[str | None] = mapped_column(String(300))
    evidence: Mapped[list[dict] | None] = mapped_column(JSON)
    fields: Mapped[list[dict] | None] = mapped_column(JSON)
