from uuid import UUID

from fastapi import APIRouter, Request

from app.core.security import Buyer, User
from app.modules.accounts.project_roles import require_project_role, require_resource_role
from app.modules.compliance.models import PolicyVersion, RiskRun
from app.infra.database import DB
from app.infra.idempotency import once
from app.modules.compliance.schemas import ImportPublication, OrganizationPolicyCreate, PolicyCreate, RiskCreate, RiskDecisionCreate
from app.modules.compliance.service import ComplianceService


router = APIRouter(prefix="/api/v1", tags=["制度与合同风险审查"])


@router.get("/organization/policy-versions")
def organization_policies(db: DB, actor: Buyer):
    return ComplianceService(db, actor).organization_policies()


@router.post("/organization/policy-versions", status_code=201)
def create_organization_policy(body: OrganizationPolicyCreate, request: Request, db: DB, actor: Buyer):
    return once(db, actor, request, body, lambda tx: ComplianceService(tx, actor).create_policy(None, body))


@router.post("/organization/policy-versions/{policy_id}/publish")
def publish_organization_policy(policy_id: UUID, db: DB, actor: Buyer, body: ImportPublication | None = None):
    return ComplianceService(db, actor).publish(policy_id, organization=True, confirmed=bool(body))


@router.get("/projects/{project_id}/policy-versions")
def policy_versions(project_id: UUID, db: DB, actor: User):
    return ComplianceService(db, actor).policies(project_id)


@router.post("/projects/{project_id}/policy-versions", status_code=201)
def create_policy(project_id: UUID, body: PolicyCreate, request: Request, db: DB, actor: User):
    require_project_role(db, actor, project_id, "buyer")
    return once(db, actor, request, body, lambda tx: ComplianceService(tx, actor).create_policy(project_id, body))


@router.post("/policy-versions/{policy_id}/publish")
def publish(policy_id: UUID, db: DB, actor: User):
    require_resource_role(db, actor, PolicyVersion, policy_id, "buyer")
    return ComplianceService(db, actor).publish(policy_id)


@router.get("/projects/{project_id}/risk-review-runs")
def risk_runs(project_id: UUID, db: DB, actor: User):
    return ComplianceService(db, actor).list_runs(project_id)


@router.post("/projects/{project_id}/risk-review-runs", status_code=202)
def start_review(project_id: UUID, body: RiskCreate, request: Request, db: DB, actor: User):
    require_project_role(db, actor, project_id, "buyer")
    return once(db, actor, request, body, lambda tx: ComplianceService(tx, actor).start(project_id, body))


@router.get("/risk-review-runs/{run_id}")
def risk_run(run_id: UUID, db: DB, actor: User):
    return ComplianceService(db, actor).detail(run_id)


@router.post("/risk-review-runs/{run_id}/decisions", status_code=201)
def review_decision(run_id: UUID, body: RiskDecisionCreate, request: Request, db: DB, actor: User):
    require_resource_role(db, actor, RiskRun, run_id, "buyer")
    return once(db, actor, request, body, lambda tx: ComplianceService(tx, actor).decide(run_id, body))
