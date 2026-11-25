from collections import defaultdict
from hashlib import sha256
from json import dumps
from uuid import UUID

from fastapi import APIRouter
from sqlalchemy import select

from app.core.security import User
from app.infra.database import DB
from app.modules.accounts.project_roles import require_project_role
from app.modules.approval.models import ApprovalDecision, ApprovalTask
from app.modules.compliance.models import RiskDecision, RiskRun
from app.modules.documents.models import Attachment, ParseJob
from app.modules.documents.materials import contract_changes, quotation_materials
from app.modules.evaluation.models import EvaluationRun
from app.modules.procurement.models import Project, RequirementVersion
from app.modules.procurement.repository import ProcurementRepository


router = APIRouter(prefix="/api/v1/projects/{project_id}", tags=["补件清单"])
CONSTRAINT_LABELS = {"MAX_BUDGET": "预算上限", "MAX_DELIVERY_DAYS": "交期上限"}
DOCUMENT_LABELS = {"FAILED": "解析失败", "NEEDS_REVIEW": "解析字段待核",
                   "QUEUED": "等待解析", "SUBMITTED": "解析中", "RUNNING": "解析中"}
QUALIFICATION_LABELS = {"MISSING": "缺少证书", "MISSING_ORIGINAL": "续期原件缺失",
                        "UNLINKED": "报价未关联供应商档案", "EXPIRED": "证书已过期",
                        "REVOKED": "证书已作废", "UNCONFIRMED_DATES": "证书有效期待核"}


def latest(db, statement, model):
    return db.scalar(statement.order_by(model.created_at.desc(), model.id.desc()).limit(1))


@router.get("/gaps")
def project_gaps(project_id: UUID, db: DB, actor: User):
    require_project_role(db, actor, project_id, "buyer")
    return {"items": active_gaps(db, project_id)}


def active_gaps(db, project_id):
    quotes = ProcurementRepository(db).list_quotations(project_id, active_only=True)
    names = {str(quote.versions[-1].id): quote.supplier_name for quote in quotes if quote.versions}
    checks = []

    def add(stage, status, title, detail="", version_id=None, *, origin=None):
        key = sha256(dumps([stage, version_id, origin or title]).encode()).hexdigest()
        checks.append({"key": key, "stage": stage, "status": status, "title": title, "detail": detail,
                       "quotation_version_id": version_id, "supplier": names.get(version_id)})

    requirement_id = db.scalar(select(RequirementVersion.id)
                               .where(RequirementVersion.project_id == project_id, RequirementVersion.published_at.is_not(None))
                               .order_by(RequirementVersion.version.desc()).limit(1))
    if not requirement_id:
        add("requirements", "OPEN", "尚未发布采购需求")
    if not names:
        add("quotations", "OPEN", "尚无有效供应商报价")
    version_ids = [UUID(identifier) for identifier in names]
    documents = defaultdict(list)
    materials = []
    if version_ids:
        rows = db.execute(select(Attachment, ParseJob).outerjoin(ParseJob)
                          .where(Attachment.quotation_version_id.in_(version_ids), Attachment.trashed_at.is_(None))
                          .order_by(Attachment.created_at, Attachment.id))
        for attachment, job in rows:
            if job is not None:
                materials.append((attachment, job))
            documents[str(attachment.quotation_version_id)].append((attachment, job))
    for identifier in names:
        if not any(attachment.purpose != "CONTRACT" for attachment, _ in documents[identifier]):
            add("attachments", "OPEN", "尚未上传报价附件", version_id=identifier)
        for attachment, job in documents[identifier]:
            status = job.status if job else "FAILED"
            if status in DOCUMENT_LABELS:
                state = "PROCESSING" if status in {"QUEUED", "SUBMITTED", "RUNNING"} else "OPEN"
                add("attachments", state, attachment.name, DOCUMENT_LABELS[status], identifier, origin=str(attachment.id))

    evaluation = latest(db, select(EvaluationRun).where(EvaluationRun.project_id == project_id), EvaluationRun)
    if requirement_id and names:
        if evaluation is None:
            add("evaluation", "OPEN", "尚未发起供应商评估")
        elif evaluation.snapshot.get("category_revision", 1) != db.get(Project, project_id).category_revision:
            add("evaluation", "OPEN", "项目品类已更新", "请按新类目重新评估及审查")
        elif (evaluation.snapshot.get("requirement_version_id") != str(requirement_id)
              or {row["quotation_version_id"] for row in evaluation.snapshot["candidates"]} != set(names)):
            add("evaluation", "OPEN", "需求版本或有效报价已更新", "请用最新资料重新评估")
        elif quotation_materials(materials, evaluation.snapshot):
            add("evaluation", "OPEN", "报价材料已变化", "请按最新材料重新评估")
        elif evaluation.status != "COMPLETED":
            add("evaluation", "OPEN" if evaluation.status == "FAILED" else "PROCESSING",
                "供应商评估失败" if evaluation.status == "FAILED" else "供应商评估进行中")
        else:
            evaluation_gaps(add, evaluation)
            risk_gaps(db, add, evaluation, materials)

    task = latest(db, select(ApprovalTask).where(ApprovalTask.project_id == project_id), ApprovalTask)
    if task and task.status == "RETURNED":
        decision = db.get(ApprovalDecision, task.id)
        add("approval", "OPEN", "人工退回补件", decision.reason if decision else "", str(task.quotation_version_id),
            origin=str(task.id))
    return checks


def evaluation_gaps(add, evaluation):
    requirements = {row["id"]: row for row in evaluation.snapshot["items"]}
    for row in (evaluation.result or {}).get("candidates", []):
        identifier = row["quotation_version_id"]
        for finding in row["findings"]:
            if finding["verdict"] == "PASS":
                continue
            requirement = requirements[finding["item_id"]]
            state = "BLOCKED" if finding["verdict"] == "FAIL" and requirement["required"] else "OPEN"
            detail = (finding.get("review") or {}).get("note") or "补充报价证据并人工核验"
            add("evaluation", state, requirement["title"], detail, identifier, origin=requirement["id"])
        for finding in row.get("qualification_findings", []):
            if finding["verdict"] != "PASS":
                add("evaluation", "BLOCKED" if finding["verdict"] == "FAIL" else "OPEN",
                    finding["name"], QUALIFICATION_LABELS.get(finding["reason"], "资质待核"), identifier)
        for finding in row.get("constraint_findings", []):
            if finding["verdict"] != "PASS":
                detail = f"报价 {finding['actual']}，上限 {finding['limit']}"
                if finding.get("reason") == "TAX_BASIS_MISMATCH":
                    detail = "报价与预算税口径不一致，请补充同口径报价"
                add("evaluation", "BLOCKED" if finding["verdict"] == "FAIL" else "OPEN",
                    CONSTRAINT_LABELS[finding["code"]], detail, identifier)


def risk_gaps(db, add, evaluation, materials):
    risk = latest(db, select(RiskRun).where(RiskRun.evaluation_run_id == evaluation.id), RiskRun)
    if risk is None:
        add("compliance", "OPEN", "尚未发起合同风险审查")
        return
    if contract_changes(materials, risk.snapshot):
        add("compliance", "OPEN", "合同材料已变化", "请纳入最新合同材料重新审查")
        return
    if risk.status != "COMPLETED":
        add("compliance", "OPEN" if risk.status == "FAILED" else "PROCESSING",
            "合同风险审查失败" if risk.status == "FAILED" else "合同风险审查进行中")
        return
    decisions = {}
    for row in db.scalars(select(RiskDecision).where(RiskDecision.run_id == risk.id)
                          .order_by(RiskDecision.reviewed_at.desc(), RiskDecision.id.desc())):
        decisions.setdefault((str(row.quotation_version_id), str(row.clause_id)), row)
    clauses = {row["id"]: row for row in risk.snapshot["clauses"]}
    for row in (risk.result or {}).get("candidates", []):
        identifier = row["quotation_version_id"]
        for finding in row["findings"]:
            clause = clauses[finding["clause_id"]]
            decision = decisions.get((identifier, finding["clause_id"]))
            verdict = decision.verdict if decision else "UNKNOWN"
            if verdict == "NO_ISSUE" or (verdict == "UNKNOWN" and not clause.get("required", True)):
                continue
            detail = decision.note if decision else "补充合同证据并复核制度条文"
            add("compliance", "BLOCKED" if verdict == "RISK" else "OPEN", clause["title"], detail, identifier,
                origin=clause["id"])
