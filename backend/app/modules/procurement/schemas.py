from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints, field_validator, model_validator

from app.common.schemas import Contract

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class ProjectCreate(Contract):
    name: Title
    category: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class ProjectUpdate(ProjectCreate):
    settings_revision: int = Field(ge=1)


class ProjectView(ProjectCreate):
    id: UUID
    role: str | None = None
    settings_revision: int


class TrashedProjectView(ProjectView):
    trashed_at: datetime
    purge_at: datetime | None = None
    retention_reason: str | None = None
    purge_requested_at: datetime | None = None
    purge_retry_at: datetime | None = None


class ProjectPurgeRequest(Contract):
    trashed_at: datetime


class TechnicalCriterion(Contract):
    operator: Literal["EQUAL", "MIN", "MAX", "RANGE"]
    value: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)] | None = None
    minimum: Decimal | None = Field(default=None, max_digits=18, decimal_places=6)
    maximum: Decimal | None = Field(default=None, max_digits=18, decimal_places=6)
    unit: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=24)] | None = None

    @model_validator(mode="after")
    def consistent_fields(self):
        fields = {
            "EQUAL": (True, False, False), "MIN": (False, True, False),
            "MAX": (False, False, True), "RANGE": (False, True, True),
        }
        if tuple(value is not None for value in (self.value, self.minimum, self.maximum)) != fields[self.operator]:
            raise ValueError("核验条件与比较方式不一致")
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("核验下限不能大于上限")
        return self


class ItemFields(Contract):
    title: Title
    specification: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    quantity: Decimal = Field(gt=0, max_digits=14, decimal_places=3)
    unit: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=24)]
    required: bool = True
    technical_criterion: TechnicalCriterion | None = None


class ItemCreate(ItemFields):
    excerpt_ids: list[UUID] = Field(default_factory=list, max_length=8)


class RequirementSource(Contract):
    import_id: UUID
    excerpt_id: UUID
    filename: str
    page: int


class ItemView(ItemFields):
    id: UUID
    position: int
    source_refs: list[RequirementSource] | None = None


class RequirementConstraints(Contract):
    max_budget: Decimal | None = Field(default=None, ge=0, max_digits=16, decimal_places=2)
    tax_included: bool = True
    max_delivery_days: int | None = Field(default=None, ge=0, le=3650)


class RequirementCreate(Contract):
    due_date: date
    items: list[ItemCreate] = Field(min_length=1, max_length=100)
    constraints: RequirementConstraints | None = None
    source_import_id: UUID | None = None
    due_date_excerpt_id: UUID | None = None


class DraftItem(ItemFields):
    id: UUID | None = None
    retain_sources: bool = True


class RequirementDraftUpdate(Contract):
    draft_revision: int = Field(ge=1)
    due_date: date
    items: list[DraftItem] = Field(min_length=1, max_length=100)
    constraints: RequirementConstraints | None = None

    @field_validator("items")
    @classmethod
    def unique_items(cls, items):
        identifiers = [item.id for item in items if item.id is not None]
        if len(set(identifiers)) != len(identifiers):
            raise ValueError("同一需求项只能出现一次")
        return items


class RequirementView(Contract):
    due_date: date
    due_date_source: RequirementSource | None = None
    constraints: RequirementConstraints | None = None
    id: UUID
    version: int
    items: list[ItemView]
    published_by: str | None
    published_at: datetime | None
    draft_revision: int
    copied_from_version: int | None = None

    @field_validator("published_at")
    @classmethod
    def normalize_publication_time(cls, value: datetime | None):
        # SQLite returns naive database timestamps stored in UTC.
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value


class QuotationVersionCreate(Contract):
    amount: Decimal = Field(ge=0, max_digits=16, decimal_places=2)
    tax_included: bool
    delivery_days: int = Field(ge=0, le=3650)


class QuotationVersionView(QuotationVersionCreate):
    id: UUID
    version: int
    created_by: str
    created_at: datetime


class QuotationCreate(Contract):
    supplier_name: Title
    supplier_id: UUID | None = None
    version: QuotationVersionCreate


class QuotationView(Contract):
    id: UUID
    supplier_id: UUID | None = None
    supplier_name: str
    versions: list[QuotationVersionView]
    voided_at: datetime | None = None
    voided_by: str | None = None
    void_reason: str | None = None


class QuotationVoid(Contract):
    version_id: UUID
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class ProjectDetail(ProjectView):
    requirements: list[RequirementView]
    quotations: list[QuotationView]
