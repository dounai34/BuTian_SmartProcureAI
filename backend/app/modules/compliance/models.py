from datetime import date, datetime, timezone
from uuid import UUID

from pgvector.sqlalchemy import Vector
from sqlalchemy import DateTime, ForeignKey, Index, JSON, String, Text, UniqueConstraint, func, true
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.common.models import Base, Identified


EMBEDDING_DIMENSIONS = 1024


class PolicyVersion(Identified, Base):
    __tablename__ = "policy_version"
    __table_args__ = (
        UniqueConstraint("project_id", "code", "version", name="uq_policy_revision"),
        Index("uq_org_policy_revision", "organization_id", "code", "version", unique=True),
    )

    project_id: Mapped[UUID | None] = mapped_column(ForeignKey("procurement_project.id"), index=True)
    organization_id: Mapped[UUID | None] = mapped_column(ForeignKey("organization.id", name="fk_policy_organization"))
    category: Mapped[str | None] = mapped_column(String(80))
    code: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(String(120))
    source: Mapped[str] = mapped_column(String(300))
    version: Mapped[int]
    effective_from: Mapped[date]
    effective_until: Mapped[date | None]
    created_by: Mapped[str] = mapped_column(String(80))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    published_by: Mapped[str | None] = mapped_column(String(80))
    import_id: Mapped[UUID | None] = mapped_column(ForeignKey('policy_import.id', name='fk_policy_import'))
    clauses: Mapped[list["PolicyClause"]] = relationship(lazy="selectin", order_by="PolicyClause.position")


class PolicyClause(Identified, Base):
    __tablename__ = "policy_clause"
    __table_args__ = (UniqueConstraint("policy_version_id", "number", name="uq_policy_clause_number"),)

    policy_version_id: Mapped[UUID] = mapped_column(ForeignKey("policy_version.id"), index=True)
    position: Mapped[int]
    number: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(String(100))
    text: Mapped[str] = mapped_column(Text)
    source_refs: Mapped[list[dict] | None] = mapped_column(JSON)
    required: Mapped[bool] = mapped_column(server_default=true())


class PolicyEmbedding(Base):
    __tablename__ = "policy_clause_embedding"

    clause_id: Mapped[UUID] = mapped_column(ForeignKey("policy_clause.id"), primary_key=True)
    profile: Mapped[str] = mapped_column(String(64), primary_key=True, index=True)
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIMENSIONS).with_variant(JSON(), "sqlite"))


class RiskRun(Identified, Base):
    __tablename__ = "risk_review_run"

    project_id: Mapped[UUID] = mapped_column(ForeignKey("procurement_project.id"), index=True)
    evaluation_run_id: Mapped[UUID] = mapped_column(ForeignKey("evaluation_run.id"))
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


class RiskDecision(Identified, Base):
    __tablename__ = "risk_review_decision"

    run_id: Mapped[UUID] = mapped_column(ForeignKey("risk_review_run.id"), index=True)
    quotation_version_id: Mapped[UUID] = mapped_column(ForeignKey("quotation_version.id"))
    clause_id: Mapped[UUID] = mapped_column(ForeignKey("policy_clause.id"))
    verdict: Mapped[str] = mapped_column(String(16))
    evidence_ids: Mapped[list[str]] = mapped_column(JSON)
    note: Mapped[str] = mapped_column(Text)
    reviewed_by: Mapped[str] = mapped_column(String(80))
    reviewed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
