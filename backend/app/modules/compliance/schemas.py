from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints, model_validator

from app.common.schemas import Contract


Number = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]


class ClauseCreate(Contract):
    excerpt_ids: list[UUID] = Field(default_factory=list, max_length=20)
    required: bool = True
    number: Number
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2500)]


class PolicyCreate(Contract):
    code: Number
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    source: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
    effective_from: date
    effective_until: date | None = None
    clauses: list[ClauseCreate] = Field(min_length=1, max_length=25)

    @model_validator(mode="after")
    def check_policy(self):
        if self.effective_until and self.effective_until < self.effective_from:
            raise ValueError("制度失效日不得早于生效日")
        if len({clause.number for clause in self.clauses}) != len(self.clauses):
            raise ValueError("同一制度版本的条文编号必须唯一")
        return self


class OrganizationPolicyCreate(PolicyCreate):
    import_id: UUID | None = None
    category: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)] | None = None


class ImportPublication(Contract):
    confirmed: Literal[True]


class RiskCreate(Contract):
    evaluation_run_id: UUID
    attachment_ids: list[UUID] = Field(default_factory=list, max_length=40)
    as_of: date | None = None
    use_model: bool = False


class RiskDecisionCreate(Contract):
    quotation_version_id: UUID
    clause_id: UUID
    verdict: Literal["RISK", "NO_ISSUE", "UNKNOWN"]
    evidence_ids: list[UUID] = Field(default_factory=list, max_length=5)
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]

    @model_validator(mode="after")
    def check_evidence(self):
        if len(set(self.evidence_ids)) != len(self.evidence_ids):
            raise ValueError("证据引用不能重复")
        if self.verdict != "UNKNOWN" and not self.evidence_ids:
            raise ValueError("确认风险或未见风险必须关联合同证据")
        return self
