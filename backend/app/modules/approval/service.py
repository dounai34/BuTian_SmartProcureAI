from datetime import date, datetime, timezone
from hashlib import sha256
from json import dumps
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, defer

from app.core.security import Actor
from app.modules.accounts.organizations import Organization
from app.modules.accounts.project_roles import project_role, require_project_role
from app.modules.accounts.roles import DEMO_NAMES, active_role
from app.modules.approval.models import ApprovalDecision, ApprovalReviewer, ApprovalTask, Report
from app.modules.approval.routing import assignments, reviewer_views, waiting
from app.modules.approval.report import TEMPLATE_VERSION, render_report
from app.modules.approval.schemas import ApprovalCreate, DecisionCreate
from app.modules.audit.models import AuditEvent
from app.modules.compliance.models import RiskDecision
from app.modules.compliance.service import ComplianceService
from app.modules.documents.models import Attachment
from app.modules.documents.materials import contract_changes, latest_materials, quotation_materials, unfinished_quotation
from app.modules.evaluation.service import EvaluationService, UTC8
from app.modules.evaluation.rule_sets import qualifications
from app.modules.operations.queue import enqueue
from app.modules.procurement.models import Project, ProjectMember
from app.modules.procurement.repository import ProcurementRepository
from app.modules.procurement.workflow_models import GapTask


OUTCOMES = {"APPROVE": "APPROVED", "REJECT": "REJECTED", "RETURN": "RETURNED", "WITHDRAW": "WITHDRAWN"}


def digest(data: dict) -> str:
    return sha256(dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def report_view(report: Report):
    return {
        "id": report.id, "task_id": report.task_id, "template_version": report.template_version,
        "content_hash": report.content_hash, "created_at": report.created_at,
        "storage": "OSS" if report.object_key else "DATABASE",
    }


REPORT_PREFIX = "smartprocure/reports/"


def archive_report(db, task, decision, *, actor, storage=None):
    existing = db.scalar(select(Report).where(Report.task_id == task.id).options(defer(Report.content)))
    if existing:
        return existing
    html = render_report(task, decision, reviewer_views(assignments(db, task.id)))
    now = datetime.now(timezone.utc)
    report = Report(task_id=task.id, template_version=TEMPLATE_VERSION, content=html, created_at=now,
                    content_hash=sha256(html.encode()).hexdigest())
    if storage is not None:
        report.object_key = f"{task.id}/{report.content_hash}.html"
        storage.put(report.object_key, html.encode(), "text/html; charset=utf-8", prefix=REPORT_PREFIX)
        report.content = ""
    db.add(report)
    db.flush()
    db.add(AuditEvent(
        project_id=task.project_id, task_id=task.id, actor=actor, action="REPORT_ARCHIVED",
        occurred_at=now, detail={
            "report_id": str(report.id), "snapshot_hash": task.snapshot_hash, "content_hash": report.content_hash,
        },
    ))
    return report


class ApprovalService:
    def __init__(self, db: Session, actor: Actor):
        self.db = db
        self.actor = actor
        self.projects = ProcurementRepository(db)
        self.evaluations = EvaluationService(db, actor)
        self.compliance = ComplianceService(db, actor)

    def project(self, project_id, *, lock=False):
        if self.actor.role == "requester" and project_role(self.db, self.actor, project_id) is None:
            raise HTTPException(403, "需要采购、审批或审计人员权限")
        project = self.projects.get_project(project_id, self.actor.name, organization_id=self.actor.organization_id, lock=lock)
        if project is None:
            raise HTTPException(404, "找不到采购项目")
        require_project_role(self.db, self.actor, project_id, "buyer", "approver", "auditor")
        if lock and self.db.get_bind().dialect.name == "sqlite":
            # SQLite ignores SELECT FOR UPDATE. Take the write lock before checking the source snapshot.
            updated = self.db.execute(
                update(Project).where(Project.id == project_id, Project.trashed_at.is_(None)).values(name=Project.name)
            )
            if updated.rowcount != 1:
                raise HTTPException(404, "找不到采购项目")
        return project

    def task(self, task_id: UUID, *, lock=False):
        task = self.db.get(ApprovalTask, task_id)
        if task is None:
            raise HTTPException(404, "找不到审批任务")
        self.project(task.project_id, lock=lock)
        if lock:
            self.db.refresh(task, with_for_update=True)
        return task

    def _ensure_current(self, project, evaluation):
        if project.category_revision != evaluation.get("category_revision", 1):
            raise HTTPException(409, "项目品类已变化，请重新评估与审查")
        requirements = [version for version in self.projects.list_requirements(project.id)
                        if version.published_at is not None]
        quotes = self.projects.list_quotations(project.id, active_only=True)
        current = {str(quote.versions[-1].id) for quote in quotes}
        captured = {row["quotation_version_id"] for row in evaluation["candidates"]}
        if not requirements or str(requirements[0].id) != evaluation["requirement_version_id"] or current != captured:
            raise HTTPException(409, "已发布需求或有效报价发生变化，请重新评估与审查")
        return quotes

    def _freeze(self, project, evaluation_id, risk_id, selected_id, reason):
        evaluation = self.evaluations.get_run(evaluation_id)
        risk = self.compliance.get_run(risk_id)
        if evaluation.project_id != project.id or risk.project_id != project.id:
            raise HTTPException(422, "评估和风险审查必须属于当前项目")
        if (evaluation.status != "COMPLETED" or risk.status != "COMPLETED"
                or evaluation.result is None or risk.result is None or risk.evaluation_run_id != evaluation.id):
            raise HTTPException(409, "请选择已完成且相互关联的评估和风险审查")
        self.db.get(Organization, project.organization_id, with_for_update=True)
        captured = evaluation.snapshot
        quotes = self._ensure_current(project, captured)
        materials = latest_materials(self.db, [UUID(row["quotation_version_id"]) for row in captured["candidates"]])
        if quotation_materials(materials, captured) or unfinished_quotation(materials):
            raise HTTPException(409, "报价材料已变化或仍在解析，请完成重新评估后再送审")
        if contract_changes(materials, risk.snapshot, selected_id):
            raise HTTPException(409, "推荐供应商的合同材料已变化，请重新审查")
        pending = self.db.scalars(select(GapTask).where(
            GapTask.project_id == project.id, GapTask.status == "SUBMITTED",
        ))
        versions = {row["quotation_version_id"] for row in captured["candidates"]}
        if any(task.gap.get("quotation_version_id") in versions and
               (task.history[-1].get("attachment_id") or task.history[-1].get("document")) for task in pending):
            raise HTTPException(409, "报价或合同补件正在等待采购人员复核")
        version_id = str(selected_id)
        candidates = {row["quotation_version_id"]: row for row in captured["candidates"]}
        scores = {row["quotation_version_id"]: row for row in evaluation.result["candidates"]}
        score = scores.get(version_id)
        if not score or score["eligibility"] != "ELIGIBLE" or score["scoring_status"] != "RANKED":
            raise HTTPException(422, "推荐供应商须通过准入并取得正式排名")
        candidate = candidates[version_id]
        risk_candidate = next((row for row in risk.snapshot["candidates"] if row["quotation_version_id"] == version_id), None)
        if risk_candidate is None:
            raise HTTPException(409, "推荐供应商缺少合同审查结果")
        rules = captured.get('rule_set')
        if rules and rules['required_qualifications']:
            current_qualifications = qualifications(self.db, project.organization_id, quotes,
                                                   rules['required_qualifications'], datetime.now(UTC8).date())
            if current_qualifications[version_id] != candidate.get('qualification_findings', []):
                raise HTTPException(409, '供应商资质或有效期已变化，请重新评估')
        clauses = risk.snapshot["clauses"]
        applicable = self.compliance._applicable_clauses(project.id, date.fromisoformat(risk.snapshot["as_of"]))
        if {row["id"] for row in applicable} != {row["id"] for row in clauses}:
            raise HTTPException(409, "适用制度已变化，请重新发起合同风险审查")

        rows = self.db.scalars(
            select(RiskDecision).where(RiskDecision.run_id == risk.id, RiskDecision.quotation_version_id == selected_id)
            .order_by(RiskDecision.reviewed_at, RiskDecision.id)
        )
        decisions = {str(row.clause_id): row for row in rows}
        for clause in clauses:
            decision = decisions.get(clause['id'])
            if decision and decision.verdict == 'RISK':
                raise HTTPException(409, '推荐供应商仍有已确认风险，请处理合同问题后再提交')
            if clause.get('required', True) and (decision is None or decision.verdict != 'NO_ISSUE' or not decision.evidence_ids):
                raise HTTPException(409, '推荐供应商仍有必审条款待核，请完成复核后再提交')

        contract_evidence = {span["id"]: span for span in risk_candidate["evidence"]}
        risks = []
        for clause in clauses:
            decision = decisions.get(clause['id'])
            risks.append({**clause, **({
                'decision_id': str(decision.id), 'verdict': decision.verdict,
                'reviewed_by': decision.reviewed_by, 'reviewed_at': decision.reviewed_at.isoformat(),
                'note': decision.note, 'evidence': [contract_evidence[eid] for eid in decision.evidence_ids],
            } if decision else {'verdict': 'UNKNOWN', 'reviewed_by': None, 'reviewed_at': None, 'note': None, 'evidence': []})})

        evidence = {span["id"]: span for span in candidate["evidence"]}
        findings = {row["item_id"]: row for row in score["findings"]}
        requirements = []
        for item in captured["items"]:
            finding = findings[item["id"]]
            review = finding["review"] or {}
            requirements.append({
                **item, "verdict": finding["verdict"], "note": review.get("note"),
                "reviewed_by": review.get("reviewed_by"), "reviewed_at": review.get("reviewed_at"),
                "evidence": [evidence[eid] for eid in review.get("evidence_ids", [])],
            })
        attachments = {
            UUID(span["attachment_id"])
            for item in risks + requirements for span in item["evidence"]
        }
        active = set(self.db.scalars(
            select(Attachment.id).where(Attachment.id.in_(attachments), Attachment.trashed_at.is_(None))
            .with_for_update(of=Attachment)
        ))
        if active != attachments:
            raise HTTPException(409, "引用原件已移入回收站，请恢复附件或重新评估和审查")

        standings = []
        for row in scores.values():
            source = candidates[row["quotation_version_id"]]
            standings.append({
                **{key: source[key] for key in ("supplier_name", "version", "amount", "tax_included", "delivery_days")},
                **{key: row[key] for key in ("eligibility", "score", "rank", "components", "scoring_status")},
            })
        standings.sort(key=lambda row: (row["rank"] is None, row["rank"] or 0, row["supplier_name"]))
        return {
            "project_name": project.name, "category": project.category, "reason": reason,
            "evaluation": {
                **{key: captured[key] for key in ("rule_version", "requirement_version", "due_date", "weights", "tax_included")},
                "snapshot_hash": evaluation.snapshot_hash, "baselines": evaluation.result["baselines"],
                "due_date_source": captured.get("due_date_source"),
                **({"rule_set": rules} if rules else {}),
            },
            "risk": {"snapshot_hash": risk.snapshot_hash, "as_of": risk.snapshot["as_of"]},
            "selected": {
                "supplier_name": candidate["supplier_name"], "version": candidate["version"],
                "score": score["score"], "rank": score["rank"], "requirements": requirements, "risks": risks,
                "constraint_findings": score.get("constraint_findings", []), "fulfillment": candidate.get("fulfillment", []),
                "fulfillment_metrics": candidate.get("fulfillment_metrics"),
                **({"qualifications": candidate["qualification_findings"]} if rules else {}),
            },
            "standings": standings,
        }

    def list(self, project_id):
        self.project(project_id)
        return [self.summary(task) for task in self.db.scalars(
            select(ApprovalTask).where(ApprovalTask.project_id == project_id)
            .order_by(ApprovalTask.created_at.desc(), ApprovalTask.id.desc()).limit(50)
        )]

    def summary(self, task):
        return {
            "id": task.id, "status": task.status, "version": task.version, "created_at": task.created_at,
            "submitted_by": task.submitted_by, "approver": task.approver, "snapshot_hash": task.snapshot_hash,
            "supplier_name": task.snapshot["selected"]["supplier_name"],
            "workflow_status": task.workflow_status, "workflow_retry_at": task.workflow_retry_at,
        }

    def detail(self, task):
        reviewers = assignments(self.db, task.id) if task.snapshot.get("approval_route") else []
        pending = [row.principal for row in waiting(reviewers)] if reviewers else [task.approver]
        decision = self.db.get(ApprovalDecision, task.id)
        report = self.db.scalar(select(Report).where(Report.task_id == task.id).options(defer(Report.content)))
        return {
            **self.summary(task), "evaluation_run_id": task.evaluation_run_id, "risk_run_id": task.risk_run_id,
            "snapshot": task.snapshot, "report": report_view(report) if report else None,
            "pending_approvers": pending if task.status == "PENDING" else [],
            "reviewers": reviewer_views(reviewers),
            "decision": None if decision is None else {
                "outcome": decision.outcome, "actor": decision.actor, "reason": decision.reason,
                "decided_at": decision.decided_at,
            },
        }

    def add_event(self, task, action, now, **detail):
        self.db.add(AuditEvent(project_id=task.project_id, task_id=task.id, actor=self.actor.name, action=action,
                               occurred_at=now, detail={"snapshot_hash": task.snapshot_hash, **detail}))

    def submit(self, project_id, body: ApprovalCreate, settings):
        project = self.project(project_id, lock=True)
        require_project_role(self.db, self.actor, project_id, "buyer")
        route = project.approval_route
        approver = route[0][0] if route else project.approver_principal
        demo = approver is None and self.actor.name == DEMO_NAMES["buyer"]
        if demo:
            approver = DEMO_NAMES["approver"]
        if not approver:
            raise HTTPException(409, "请先在项目权限中指定审批人员")
        names = {name for step in route for name in step} if route else {approver}
        if self.actor.name in names:
            raise HTTPException(409, "送审人不能参与本次审批")
        for name in sorted(names):
            member = self.db.get(ProjectMember, (project_id, name))
            base_role = active_role(self.db, settings, name, lock=True, organization_id=project.organization_id)
            if not base_role or (member.role if member and member.role else base_role) != "approver" or (member is None and not demo):
                raise HTTPException(409, "请先在项目权限中指定已启用的审批人员")
            if member is None:
                self.db.add(ProjectMember(project_id=project_id, principal=name))
        if self.db.scalar(select(ApprovalTask.id).where(ApprovalTask.project_id == project_id, ApprovalTask.status == "PENDING")):
            raise HTTPException(409, "本项目已有待审批任务")
        snapshot = self._freeze(project, body.evaluation_run_id, body.risk_run_id, body.quotation_version_id, body.reason)
        if route:
            snapshot["approval_route"] = route
        now = datetime.now(timezone.utc)
        task = ApprovalTask(
            project_id=project_id, **body.model_dump(exclude={"reason"}), approver=approver,
            status="PENDING", version=1, snapshot_hash=digest(snapshot), snapshot=snapshot,
            created_at=now, submitted_by=self.actor.name, workflow_status="QUEUED",
        )
        self.db.add(task)
        try:
            self.db.flush()
            if route:
                self.db.add_all(ApprovalReviewer(task_id=task.id, principal=name, step=step)
                                for step, reviewers in enumerate(route, start=1) for name in reviewers)
            self.add_event(task, "APPROVAL_SUBMITTED", now, to_status=task.status, version=1, reason=body.reason)
            enqueue(self.db, "evaluation", "approval-start", task.id)
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            raise HTTPException(409, "审批任务已变化，请刷新") from exc
        return self.detail(task)

    def decide(self, task_id, body: DecisionCreate):
        task = self.task(task_id, lock=True)
        require_project_role(self.db, self.actor, task.project_id, "approver")
        if task.status != "PENDING" or task.version != body.version or task.snapshot_hash != body.snapshot_hash:
            raise HTTPException(409, "审批任务或快照已变化，请刷新")
        if task.workflow_status != "WAITING":
            raise HTTPException(409, "审批流程正在准备，检查点就绪后可审批")
        route = task.snapshot.get("approval_route")
        reviewers = assignments(self.db, task.id) if route else []
        active = {row.principal: row for row in waiting(reviewers)}
        named = self.actor.name in active if route else self.actor.name == task.approver
        if not named or self.actor.name == task.submitted_by:
            raise HTTPException(403, "仅本级待签审批人员可处理，送审人不能审批")
        if body.outcome == "APPROVE":
            project = self.project(task.project_id)
            current = self._freeze(project, task.evaluation_run_id, task.risk_run_id, task.quotation_version_id,
                                   task.snapshot["reason"])
            current["project_name"] = task.snapshot["project_name"]
            if route:
                current["approval_route"] = route
            if digest(current) != task.snapshot_hash:
                raise HTTPException(409, "核验材料已变化，请退回后重新提交")

        now = datetime.now(timezone.utc)
        values = {"status": OUTCOMES[body.outcome], "version": body.version + 1, "approver": self.actor.name,
                  "workflow_status": "RESUMING", "workflow_retry_at": None}
        reviewer = active.get(self.actor.name)
        if reviewer is not None:
            reviewer.outcome, reviewer.reason, reviewer.decided_at = body.outcome, body.reason, now
            pending = waiting(reviewers)
            if body.outcome == "APPROVE" and pending:
                values.update(status="PENDING", approver=pending[0].principal, workflow_status="WAITING")
        status = values["status"]
        changed = self.db.execute(
            update(ApprovalTask).where(ApprovalTask.id == task.id, ApprovalTask.status == "PENDING",
                                       ApprovalTask.version == body.version)
            .values(**values)
        ).rowcount
        if changed != 1:
            raise HTTPException(409, "审批任务已被处理，请刷新")
        if status != "PENDING":
            self.db.add(ApprovalDecision(task_id=task.id, outcome=body.outcome, actor=self.actor.name,
                                         reason=body.reason, decided_at=now))
            enqueue(self.db, "evaluation", "approval-resume", task.id)
        self.add_event(task, "APPROVAL_STEP_DECIDED" if status == "PENDING" else "APPROVAL_DECIDED",
                       now, from_status="PENDING", to_status=status, version=body.version + 1,
                       reason=body.reason, outcome=body.outcome, step=reviewer.step if reviewer else None)
        self.db.commit()
        return self.detail(task)

    def withdraw(self, task_id, body):
        task = self.task(task_id, lock=True)
        require_project_role(self.db, self.actor, task.project_id, "buyer")
        if task.submitted_by != self.actor.name:
            raise HTTPException(403, "仅原送审人可撤回申请")
        now = datetime.now(timezone.utc)
        new_version = body.version + 1
        changed = self.db.execute(update(ApprovalTask).where(
            ApprovalTask.id == task.id, ApprovalTask.status == "PENDING",
            ApprovalTask.version == body.version, ApprovalTask.snapshot_hash == body.snapshot_hash,
        ).values(status="WITHDRAWN", version=new_version, workflow_status="RESUMING", workflow_retry_at=None))
        if changed.rowcount != 1:
            raise HTTPException(409, "审批任务已变化，请刷新后再撤回")
        self.db.add(ApprovalDecision(task_id=task.id, outcome="WITHDRAW", actor=self.actor.name,
                                     reason=body.reason, decided_at=now))
        self.add_event(task, "APPROVAL_WITHDRAWN", now, from_status="PENDING", to_status="WITHDRAWN",
                       version=new_version, reason=body.reason, outcome="WITHDRAW")
        enqueue(self.db, "evaluation", "approval-resume", task.id)
        self.db.commit()
        return self.detail(task)

    def generate_report(self, task_id, *, storage=None):
        task = self.task(task_id, lock=True)
        require_project_role(self.db, self.actor, task.project_id, "buyer", "approver")
        existing = self.db.scalar(select(Report).where(Report.task_id == task.id).options(defer(Report.content)))
        if existing:
            return report_view(existing)
        decision = self.db.get(ApprovalDecision, task.id)
        if task.status != "APPROVED" or decision is None or decision.outcome != "APPROVE":
            raise HTTPException(409, "批准后可生成正式报告")
        if task.workflow_status is not None:
            raise HTTPException(409, "审批流程正在恢复，报告将在完成后自动生成")
        report = archive_report(self.db, task, decision, actor=self.actor.name, storage=storage)
        self.db.commit()
        return report_view(report)

    def report(self, report_id):
        report = self.db.get(Report, report_id, options=(defer(Report.content),))
        if report is None:
            raise HTTPException(404, "找不到报告")
        self.task(report.task_id)
        return report
