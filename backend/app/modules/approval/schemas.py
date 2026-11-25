from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints

from app.common.schemas import Contract


Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class ApprovalCreate(Contract):
    evaluation_run_id: UUID
    risk_run_id: UUID
    quotation_version_id: UUID
    reason: Reason


class TaskAction(Contract):
    version: int = Field(ge=1)
    snapshot_hash: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    reason: Reason


class DecisionCreate(TaskAction):
    outcome: Literal["APPROVE", "REJECT", "RETURN"]
