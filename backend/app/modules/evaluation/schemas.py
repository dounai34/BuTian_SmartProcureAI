from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from app.common.schemas import Contract


class Weights(Contract):
    price: int = Field(default=50, ge=0, le=100)
    delivery: int = Field(default=30, ge=0, le=100)
    technical: int = Field(default=20, ge=0, le=100)

    @model_validator(mode="after")
    def total_is_one_hundred(self):
        if self.price + self.delivery + self.technical != 100:
            raise ValueError("评分权重合计必须为 100")
        return self


TieBreaker = Literal["SHARED", "PRICE", "DELIVERY"]


class EvaluationCreate(Contract):
    rule_set_id: UUID | None = None
    weights: Weights = Field(default_factory=Weights)
    tax_included: bool = True
    suggest_with_model: bool = False
    tie_breaker: TieBreaker = "SHARED"


class FindingReview(Contract):
    quotation_version_id: UUID
    requirement_item_id: UUID
    verdict: Literal["PASS", "FAIL", "UNKNOWN"]
    evidence_ids: list[UUID] = Field(default_factory=list, max_length=8)
    note: str = Field(min_length=1, max_length=500)
    actual_value: str | None = Field(default=None, min_length=1, max_length=120)
    actual_unit: str | None = Field(default=None, min_length=1, max_length=24)

    @model_validator(mode="after")
    def validate_review(self):
        self.note = self.note.strip()
        if not self.note:
            raise ValueError("请填写核验说明")
        if self.verdict != "UNKNOWN" and not self.evidence_ids:
            raise ValueError("通过或不通过必须关联原文证据")
        if len(set(self.evidence_ids)) != len(self.evidence_ids):
            raise ValueError("证据引用不能重复")
        return self


class ReviewBatch(Contract):
    findings: list[FindingReview] = Field(min_length=1, max_length=100)
