from uuid import UUID

from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from app.common.models import Base, Identified


DEFAULT_ORGANIZATION = UUID("00000000-0000-0000-0000-000000000001")
DEFAULT_ORGANIZATION_SQL = "00000000000000000000000000000001"


class Organization(Identified, Base):
    __tablename__ = "organization"

    name: Mapped[str] = mapped_column(String(120), unique=True)
