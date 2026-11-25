from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.common.models import Base
from app.modules.accounts.organizations import DEFAULT_ORGANIZATION_SQL


class Account(Base):
    __tablename__ = "account"
    __table_args__ = (
        CheckConstraint("role IN ('buyer', 'requester', 'approver', 'auditor')", name="ck_account_role"),
    )

    name: Mapped[str] = mapped_column(String(80), primary_key=True)
    organization_id: Mapped[UUID] = mapped_column(server_default=text("'" + DEFAULT_ORGANIZATION_SQL + "'"))
    display_name: Mapped[str] = mapped_column(String(100))
    role: Mapped[str] = mapped_column(String(16))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    enabled: Mapped[bool]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
