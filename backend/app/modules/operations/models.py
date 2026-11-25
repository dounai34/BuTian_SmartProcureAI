from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, Index, JSON, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.common.models import Base, Identified


class TaskOutbox(Identified, Base):
    __tablename__ = "task_outbox"
    __table_args__ = (
        Index("ix_task_outbox_pending", "queue", "created_at",
              postgresql_where=text("dispatched_at IS NULL"), sqlite_where=text("dispatched_at IS NULL")),
    )

    queue: Mapped[str] = mapped_column(String(16))
    kind: Mapped[str] = mapped_column(String(24))
    task_id: Mapped[UUID]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    trace_id: Mapped[str | None] = mapped_column(String(32))
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WorkerHeartbeat(Base):
    __tablename__ = "worker_heartbeat"

    queue: Mapped[str] = mapped_column(String(16), primary_key=True)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    transport: Mapped[str] = mapped_column(String(16))



class OperationSample(Identified, Base):
    __tablename__ = "operation_sample"

    stage: Mapped[str] = mapped_column(String(120))
    outcome: Mapped[str] = mapped_column(String(24))
    duration_ms: Mapped[int]
    task_id: Mapped[UUID | None] = mapped_column(index=True)
    trace_id: Mapped[str | None] = mapped_column(String(32), index=True)
    tokens: Mapped[int | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class AlertDelivery(Base):
    __tablename__ = "alert_delivery"

    code: Mapped[str] = mapped_column(String(80), primary_key=True)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))



class IdempotentWrite(Base):
    __tablename__ = "idempotent_write"

    organization_id: Mapped[UUID] = mapped_column(primary_key=True)
    principal: Mapped[str] = mapped_column(String(80), primary_key=True)
    operation: Mapped[str] = mapped_column(String(280), primary_key=True)
    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    result: Mapped[dict | None] = mapped_column(JSON)
