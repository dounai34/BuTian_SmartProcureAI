from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from fastapi.encoders import jsonable_encoder
from pydantic import Field
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.common.schemas import Contract
from app.core.security import Actor, User
from app.infra.database import DB
from app.modules.accounts.project_roles import project_role, require_project_role
from app.modules.accounts.roles import active_role
from app.modules.approval.models import ApprovalTask, Report
from app.modules.audit.events import record_event
from app.modules.compliance.models import RiskDecision, RiskRun
from app.modules.compliance.schemas import RiskCreate
from app.modules.compliance.service import ComplianceService
from app.modules.documents.materials import (
    PARSING, contract_changes, contract_materials, latest_materials, lock_materials, lock_project,
    quotation_materials, unfinished_quotation,
)
from app.modules.evaluation.models import EvaluationRun
from app.modules.evaluation.rules import REVIEWABLE_DOCUMENT_STATES
from app.modules.evaluation.schemas import EvaluationCreate
from app.modules.evaluation.service import EvaluationService
from app.modules.procurement.models import Project, RequirementVersion
from app.modules.procurement.repository import ProcurementRepository
from app.modules.procurement.workflow_models import ProjectWorkflow, ProjectWorkflowRevision


router = APIRouter(prefix="/api/v1/projects/{project_id}/workflow", tags=["项目采购流程"])
TERMINAL = {"COMPLETED", "REJECTED", "RETURNED", "STALE", "ACCESS_BLOCKED", "EVALUATION_FAILED", "RISK_FAILED"}
INTERVAL = timedelta(seconds=5)


class WorkflowSettings(Contract):
    evaluation: EvaluationCreate = Field(default_factory=EvaluationCreate)
    attachment_ids: list[UUID] = Field(default_factory=list, max_length=40)
    risk_use_model: bool = False


class WorkflowResume(WorkflowSettings):
    restart: Literal["current", "evaluation", "risk"] = "current"


def view(db, row):
    if row is None:
        return None
    report = db.scalar(select(Report.id).where(Report.task_id == row.approval_task_id)) if row.approval_task_id else None
    return {**{key: getattr(row, key) for key in ("id", "operator", "stage", "note", "settings",
                                                  "evaluation_run_id", "risk_run_id", "approval_task_id", "updated_at")},
            "report_id": report}


@router.get("")
def status(project_id: UUID, db: DB, actor: User):
    require_project_role(db, actor, project_id, "buyer", "requester", "approver", "auditor")
    return view(db, db.scalar(select(ProjectWorkflow).where(ProjectWorkflow.project_id == project_id)))


@router.get("/history")
def history(project_id: UUID, db: DB, actor: User):
    require_project_role(db, actor, project_id, "buyer", "requester", "approver", "auditor")
    rows = db.scalars(select(ProjectWorkflowRevision).where(ProjectWorkflowRevision.project_id == project_id)
                      .order_by(ProjectWorkflowRevision.archived_at.desc(), ProjectWorkflowRevision.id.desc()).limit(50))
    return [{key: getattr(row, key) for key in ("id", "archived_at", "archived_by", "restart_stage", "snapshot")}
            for row in rows]


@router.post("")
def resume(project_id: UUID, body: WorkflowResume, db: DB, actor: User):
    require_project_role(db, actor, project_id, "buyer")
    lock_materials(db, project_id)
    now = datetime.now(timezone.utc)
    if db.scalar(select(ApprovalTask.id).where(ApprovalTask.project_id == project_id, ApprovalTask.status == "PENDING")):
        raise HTTPException(409, "当前审批处理中，请先完成审批")
    settings = body.model_dump(mode="json", exclude={"restart"})
    row = db.scalar(select(ProjectWorkflow).where(ProjectWorkflow.project_id == project_id).with_for_update())
    if row is None:
        row = ProjectWorkflow(project_id=project_id, operator=actor.name, stage="PREPARE", note="等待检查需求与附件",
                              settings=settings, updated_at=now, next_run_at=now)
        db.add(row)
    else:
        previous_evaluation = EvaluationCreate.model_validate(row.settings["evaluation"]).model_dump(mode="json")
        changed_options = previous_evaluation != settings["evaluation"]
        if changed_options and row.evaluation_run_id and body.restart != "evaluation":
            raise HTTPException(422, "修改评估配置后，请从评估阶段重新开始")
        if body.restart == "current" and row.stage in TERMINAL - {"ACCESS_BLOCKED"}:
            raise HTTPException(409, "请选用重新评估或重新审查恢复此流程")
        reset_evaluation = body.restart == "evaluation"
        reset_risk = (reset_evaluation or body.restart == "risk"
                      or any(settings[key] != row.settings[key] for key in ("attachment_ids", "risk_use_model")))
        values = {"operator": actor.name, "settings": settings, "next_run_at": now, "updated_at": now,
                  "note": "等待 Worker 检查最新进度", "stage": "QUEUED"}
        if reset_evaluation:
            values["evaluation_run_id"] = None
        if reset_risk:
            values.update(risk_run_id=None, approval_task_id=None)
        if reset_risk:
            db.add(ProjectWorkflowRevision(project_id=project_id, archived_at=now, archived_by=actor.name,
                                           restart_stage="evaluation" if reset_evaluation else "risk",
                                           snapshot=jsonable_encoder(view(db, row))))
        changed = db.scalar(update(ProjectWorkflow).where(
            ProjectWorkflow.id == row.id, ProjectWorkflow.updated_at == row.updated_at,
        ).values(**values).returning(ProjectWorkflow.id))
        if not changed:
            raise HTTPException(409, "流程已更新，请刷新")
    try:
        db.flush()
        record_event(db, actor, "PROJECT_WORKFLOW_SCHEDULED", row.id, project_id=project_id,
                     detail={"restart": body.restart})
        db.commit()
        db.refresh(row)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "项目已有流程，请刷新") from exc
    return view(db, row)


def check_risk_ready(db, run, ranked):
    clauses = {clause["id"] for clause in run.snapshot["clauses"] if clause.get("required", True)}
    current = {}
    for row in db.scalars(select(RiskDecision).where(RiskDecision.run_id == run.id)
                          .order_by(RiskDecision.reviewed_at.desc(), RiskDecision.id.desc())):
        current.setdefault((str(row.quotation_version_id), str(row.clause_id)), row.verdict)
    return any(
        all(current.get((version, clause)) == "NO_ISSUE" for clause in clauses)
        and not any(verdict == "RISK" for (candidate, _), verdict in current.items() if candidate == version)
        for version in ranked
    )


def restart_for_materials(db, flow, actor, stage):
    db.add(ProjectWorkflowRevision(project_id=flow.project_id, archived_at=datetime.now(timezone.utc),
                                   archived_by=actor.name, restart_stage=stage, snapshot=jsonable_encoder(view(db, flow))))
    if stage == "evaluation":
        flow.evaluation_run_id = None
    flow.risk_run_id = None
    flow.approval_task_id = None
    record_event(db, actor, "PROJECT_WORKFLOW_MATERIALS_CHANGED", flow.id, project_id=flow.project_id,
                 detail={"restart": stage})
    return ("QUEUED", "项目品类、需求或报价资料已更新，准备重新评估") if stage == "evaluation" else ("QUEUED", "合同材料已更新，准备重新审查")


def coordinate(db, flow, actor):
    approval = db.scalar(select(ApprovalTask).where(
        ApprovalTask.project_id == flow.project_id, ApprovalTask.evaluation_run_id == flow.evaluation_run_id,
        ApprovalTask.risk_run_id == flow.risk_run_id,
    ).order_by(ApprovalTask.created_at.desc(), ApprovalTask.id.desc()).limit(1))
    if approval:
        flow.approval_task_id = approval.id
        if approval.status == "APPROVED":
            exists = db.scalar(select(Report.id).where(Report.task_id == approval.id))
            return ("COMPLETED", "已生成正式比选报告") if exists else ("REPORT", "已批准，等待报告归档")
        if approval.status == "PENDING":
            return "APPROVAL", "等待审批人员决定"

    requirement = db.scalar(select(RequirementVersion.id).where(
        RequirementVersion.project_id == flow.project_id, RequirementVersion.published_at.is_not(None),
    ).order_by(RequirementVersion.version.desc()).limit(1))
    quotes = ProcurementRepository(db).list_quotations(flow.project_id, active_only=True)
    versions = {quote.versions[-1].id for quote in quotes if quote.versions}
    evaluation = db.get(EvaluationRun, flow.evaluation_run_id) if flow.evaluation_run_id else None
    if evaluation is not None:
        pinned = {item["quotation_version_id"] for item in evaluation.snapshot["candidates"]}
        project = db.get(Project, flow.project_id)
        if (evaluation.snapshot["requirement_version_id"] != str(requirement)
                or pinned != {str(value) for value in versions}
                or evaluation.snapshot.get("category_revision", 1) != project.category_revision):
            return restart_for_materials(db, flow, actor, "evaluation")
    if not requirement or not versions:
        return "PREPARE", "等待发布采购需求和登记有效报价"

    materials = latest_materials(db, versions)
    if flow.evaluation_run_id is None:
        states = [job.status for attachment, job in materials if attachment.purpose != 'CONTRACT']
        if any(state in {"QUEUED", "SUBMITTED", "RUNNING"} for state in states):
            return "PREPARE", "等待已上传的报价材料解析"
        if unfinished_quotation(materials):
            return "PREPARE", "报价材料解析失败，请重试或移入回收站"
        if not any(state in REVIEWABLE_DOCUMENT_STATES for state in states):
            return "PREPARE", "等待至少一份可复核的报价附件"
        # The service uses the same connection. Its commit leaves the coordinator in control of durability.
        with Session(bind=db.connection(), join_transaction_mode="rollback_only", expire_on_commit=False) as child:
            try:
                evaluation = EvaluationService(child, actor).start(
                    flow.project_id, EvaluationCreate.model_validate(flow.settings["evaluation"]))
            except HTTPException as exc:
                return "PREPARE", exc.detail
            flow.evaluation_run_id = evaluation.id
        return "EVALUATING", "已提交材料快照，等待供应商评估"

    if quotation_materials(materials, evaluation.snapshot):
        return restart_for_materials(db, flow, actor, "evaluation")
    if flow.risk_run_id and contract_changes(materials, db.get(RiskRun, flow.risk_run_id).snapshot):
        return restart_for_materials(db, flow, actor, "risk")
    if approval and approval.status != "WITHDRAWN":
        if approval.status == "REJECTED":
            return "REJECTED", "审批已驳回"
        return "RETURNED", "审批已退回，复核补件后可重新审查或评估"
    revision = db.scalar(select(EvaluationRun).where(EvaluationRun.parent_run_id == evaluation.id,
                                                    EvaluationRun.project_id == flow.project_id)
                         .order_by(EvaluationRun.created_at.desc(), EvaluationRun.id.desc()).limit(1))
    if revision:
        flow.evaluation_run_id = revision.id
        flow.risk_run_id = None
        flow.approval_task_id = None
        return "EVALUATING", "已接续采购人员提交的核验结果"
    if evaluation.status == "FAILED":
        return "EVALUATION_FAILED", "评估失败，可重新发起评估"
    if evaluation.status != "COMPLETED":
        return "EVALUATING", "等待评估 Worker 完成"
    ranked = {row["quotation_version_id"] for row in evaluation.result["candidates"] if row["rank"] is not None}
    if not ranked:
        return "EVALUATION_REVIEW", "请核验待核条目或补充有效报价，流程将接续新的核验版本"

    if flow.risk_run_id is None:
        contracts = contract_materials(materials)
        if any(state in PARSING for state in contracts.values()):
            return "CONTRACT_SELECTION", "等待新增合同材料解析"
        if any(state not in REVIEWABLE_DOCUMENT_STATES for state in contracts.values()):
            return "CONTRACT_SELECTION", "合同材料解析失败，请重试或移入回收站"
        active = {str(attachment.id) for attachment, _ in materials if attachment.purpose != "QUOTATION"}
        selected = list(dict.fromkeys([
            *(identifier for identifier in flow.settings["attachment_ids"] if identifier in active),
            *(str(identifier) for identifier in contracts),
        ]))
        if not selected:
            return "CONTRACT_SELECTION", "请选择要复核的合同附件"
        if len(selected) > 40:
            return "CONTRACT_SELECTION", "合同材料超过 40 份，请整理材料后继续"
        with Session(bind=db.connection(), join_transaction_mode="rollback_only", expire_on_commit=False) as child:
            try:
                risk = ComplianceService(child, actor).start(flow.project_id, RiskCreate(
                    evaluation_run_id=evaluation.id, attachment_ids=selected, use_model=flow.settings["risk_use_model"]))
            except HTTPException as exc:
                return "CONTRACT_SELECTION", exc.detail
            flow.risk_run_id = risk["id"]
        return "RISK_RUNNING", "已按所选合同发起风险审查"

    risk = db.get(RiskRun, flow.risk_run_id)
    if risk.status == "FAILED":
        return "RISK_FAILED", "合同审查失败，可重新发起合同审查"
    if risk.status != "COMPLETED":
        return "RISK_RUNNING", "等待风险审查 Worker 完成"
    if check_risk_ready(db, risk, ranked):
        note = "原申请已撤回，可从审批页重新送审" if approval else "可从审批页人工提交采购建议"
        return "APPROVAL_READY", note
    return "RISK_REVIEW", "请人工复核制度条文及合同证据"


def process_project_workflow(engine, settings):
    now = datetime.now(timezone.utc)
    eligible = ProjectWorkflow.next_run_at <= now
    with Session(engine) as db:
        selected = db.execute(select(ProjectWorkflow.id, Project.id).join(Project)
                              .where(eligible, Project.trashed_at.is_(None))
                              .order_by(ProjectWorkflow.next_run_at, ProjectWorkflow.id).limit(1)).first()
        if selected is None:
            return False
        identifier, project_id = selected
        if not lock_project(db, project_id):
            return False
        claimed = db.scalar(update(ProjectWorkflow).where(ProjectWorkflow.id == identifier, eligible)
                            .values(next_run_at=now + INTERVAL).returning(ProjectWorkflow.id))
        if not claimed:
            return False
        flow = db.get(ProjectWorkflow, identifier)
        project = db.get(Project, flow.project_id)
        role = active_role(db, settings, flow.operator, organization_id=project.organization_id)
        actor = Actor(flow.operator, role or "", project.organization_id)
        if not role or project_role(db, actor, project.id) != "buyer":
            stage, note = "ACCESS_BLOCKED", "流程发起人已无项目采购权限，请由当前采购员继续"
        else:
            stage, note = coordinate(db, flow, actor)
        flow.stage, flow.note, flow.updated_at = stage, note, now
        if stage in TERMINAL:
            flow.next_run_at = None
        db.commit()
        return True
