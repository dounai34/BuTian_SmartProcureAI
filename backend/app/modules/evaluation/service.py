from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from json import dumps
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import Actor
from app.modules.audit.events import record_event
from app.modules.documents.materials import lock_materials
from app.modules.documents.models import Attachment, ParseJob
from app.modules.evaluation.matcher import model_configuration
from app.modules.evaluation.models import EvaluationRun, RuleSetVersion
from app.modules.evaluation.rule_sets import qualifications
from app.modules.evaluation.rules import REVIEWABLE_DOCUMENT_STATES, RULE_VERSION
from app.modules.evaluation.schemas import EvaluationCreate, ReviewBatch
from app.modules.operations.queue import enqueue
from app.modules.procurement.fulfillment import performance_metrics, snapshot_fulfillment
from app.modules.procurement.models import RequirementVersion
from app.modules.procurement.repository import ProcurementRepository


UTC8 = timezone(timedelta(hours=8))
MAX_CANDIDATES = 20
MAX_EVIDENCE = 120


class EvaluationService:
    def __init__(self, session: Session, actor: Actor):
        self.session = session
        self.actor = actor
        self.procurement = ProcurementRepository(session)

    def require_project(self, project_id: UUID):
        project = self.procurement.get_project(project_id, self.actor.name, organization_id=self.actor.organization_id)
        if project is None:
            raise HTTPException(404, "找不到采购项目")
        return project

    def list_runs(self, project_id: UUID):
        self.require_project(project_id)
        statement = (
            select(EvaluationRun)
            .where(EvaluationRun.project_id == project_id)
            .order_by(EvaluationRun.created_at.desc(), EvaluationRun.id.desc())
            .limit(50)
        )
        return [run_summary(run) for run in self.session.scalars(statement)]

    def get_run(self, run_id: UUID):
        run = self.session.get(EvaluationRun, run_id)
        if run is None:
            raise HTTPException(404, "找不到评估记录")
        self.require_project(run.project_id)
        return run

    def _queue(self, project_id: UUID, snapshot: dict, parent_id: UUID | None = None):
        snapshot_hash = sha256(dumps(snapshot, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        run = EvaluationRun(
            project_id=project_id, parent_run_id=parent_id, created_by=self.actor.name,
            created_at=datetime.now(timezone.utc),
            snapshot=snapshot, snapshot_hash=snapshot_hash, status="QUEUED",
        )
        self.session.add(run)
        self.session.flush()
        enqueue(self.session, "evaluation", "evaluate", run.id)
        record_event(self.session, self.actor, "EVALUATION_REVIEWED" if parent_id else "EVALUATION_STARTED",
                     run.id, project_id=project_id, detail={"snapshot_hash": snapshot_hash})
        self.session.commit()
        return run

    def start(self, project_id: UUID, body: EvaluationCreate):
        project = self.require_project(project_id)
        lock_materials(self.session, project_id)
        self.session.refresh(project)
        requirement = self.session.scalar(
            select(RequirementVersion)
            .where(RequirementVersion.project_id == project_id, RequirementVersion.published_at.is_not(None))
            .order_by(RequirementVersion.version.desc())
            .limit(1)
        )
        if requirement is None or not requirement.items:
            raise HTTPException(409, "请先发布一份包含需求项的采购需求")
        quotes = self.procurement.list_quotations(project_id, active_only=True, limit=MAX_CANDIDATES + 1)
        if not quotes:
            raise HTTPException(409, "请先登记至少一份有效供应商报价")
        if len(quotes) > MAX_CANDIDATES:
            raise HTTPException(422, f"单次评估最多支持 {MAX_CANDIDATES} 家供应商")
        model = None
        if body.suggest_with_model:
            config = model_configuration()
            if config is None:
                raise HTTPException(422, "模型建议尚未配置。可取消勾选，使用人工核验")
            model = config.profile()

        rules = None
        if body.rule_set_id:
            rules = self.session.scalar(select(RuleSetVersion).where(
                RuleSetVersion.id == body.rule_set_id, RuleSetVersion.organization_id == project.organization_id,
                RuleSetVersion.published_at.is_not(None),
            ))
            if rules is None or (rules.category is not None and rules.category != project.category):
                raise HTTPException(422, '请选择已发布且适用于本项目品类的规则集')
        weights = rules.weights if rules else body.weights.model_dump()
        tax_basis = rules.tax_included if rules else body.tax_included
        constraints = requirement.constraints or {}
        if weights["price"] and constraints.get("max_budget") is not None and tax_basis != constraints["tax_included"]:
            raise HTTPException(422, "预算上限与价格评分的税口径须一致，请调整本次评估口径或选择其他规则集")
        now = datetime.now(timezone.utc)
        as_of = now.astimezone(UTC8).date()
        checked = qualifications(self.session, project.organization_id, quotes, rules.required_qualifications, as_of) if rules else {}
        performance = snapshot_fulfillment(self.session, project.organization_id, {quote.supplier_id for quote in quotes if quote.supplier_id}, as_of)
        snapshot = {
            "captured_at": now.isoformat(),
            "project_category": project.category,
            "category_revision": project.category_revision,
            "rule_set": {"id": str(rules.id), "name": rules.name, "code": rules.code, "version": rules.version,
                         "required_qualifications": rules.required_qualifications, "as_of": as_of.isoformat()} if rules else None,
            "rule_version": "demo-3" if any(item.technical_criterion for item in requirement.items)
                            else "demo-2" if requirement.constraints else RULE_VERSION,
            "constraints": requirement.constraints,
            "requirement_version_id": str(requirement.id),
            "requirement_version": requirement.version,
            "due_date": requirement.due_date.isoformat(),
            "due_date_source": requirement.due_date_source,
            "weights": weights,
            "tie_breaker": rules.tie_breaker if rules else body.tie_breaker,
            "tax_included": tax_basis,
            "model": model,
            "items": [
                {
                    "id": str(item.id), "title": item.title, "specification": item.specification,
                    "quantity": str(item.quantity), "unit": item.unit, "required": item.required,
                    "source_refs": item.source_refs or [], "technical_criterion": item.technical_criterion,
                }
                for item in requirement.items
            ],
            "candidates": [],
        }

        versions = {quote.versions[-1].id: quote for quote in quotes}
        rows = self.session.execute(
            select(Attachment, ParseJob)
            .join(ParseJob)
            .where(Attachment.quotation_version_id.in_(versions), Attachment.trashed_at.is_(None),
                   Attachment.purpose.is_distinct_from("CONTRACT"))
            .order_by(Attachment.created_at.desc(), Attachment.id)
        )
        documents = {key: [] for key in versions}
        for attachment, job in rows:
            documents[attachment.quotation_version_id].append((attachment, job))

        for version_id, quote in versions.items():
            version = quote.versions[-1]
            evidence = []
            attachments = []
            total_evidence = 0
            for attachment, job in documents[version_id]:
                attachments.append({"id": str(attachment.id), "name": attachment.name, "status": job.status})
                if job.status not in REVIEWABLE_DOCUMENT_STATES:
                    continue
                spans = job.evidence or []
                total_evidence += len(spans)
                for span in spans[:MAX_EVIDENCE - len(evidence)]:
                    evidence.append({
                        **span, "attachment_id": str(attachment.id), "filename": attachment.name,
                        "media_type": attachment.media_type,
                    })

            history = performance.get(quote.supplier_id, [])
            snapshot["candidates"].append({
                "quotation_version_id": str(version.id), "version": version.version,
                "supplier_name": quote.supplier_name, "amount": str(version.amount),
                "tax_included": version.tax_included, "delivery_days": version.delivery_days,
                "attachments": attachments, "evidence": evidence,
                "qualification_findings": checked.get(str(version.id), []),
                "fulfillment": history, "fulfillment_metrics": performance_metrics(history),
                "evidence_truncated": total_evidence > MAX_EVIDENCE, "reviews": [],
            })

        return self._queue(project_id, snapshot)

    def review(self, source: EvaluationRun, body: ReviewBatch):
        lock_materials(self.session, source.project_id)
        if source.status != "COMPLETED" or source.result is None:
            raise HTTPException(409, "请等待评估计算完成后再核验")
        snapshot = deepcopy(source.snapshot)
        items = {item["id"] for item in snapshot["items"]}
        candidates = {row["quotation_version_id"]: row for row in snapshot["candidates"]}
        previous = {row["quotation_version_id"]: row["matching"] for row in source.result["candidates"]}
        targets = set()
        changed = datetime.now(timezone.utc).isoformat()

        for finding in body.findings:
            candidate = candidates.get(str(finding.quotation_version_id))
            item_id = str(finding.requirement_item_id)
            if candidate is None or item_id not in items:
                raise HTTPException(422, "供应商与需求项必须属于本次评估快照")
            target = (finding.quotation_version_id, item_id)
            if target in targets:
                raise HTTPException(422, "一次核验只能为每家供应商的每条需求提交一个结论")
            targets.add(target)

            by_id = {row["id"]: row for row in candidate["evidence"]}
            evidence_ids = {str(identifier) for identifier in finding.evidence_ids}
            if not evidence_ids.issubset(by_id):
                raise HTTPException(422, "引用证据必须属于该供应商报价版本")
            attachment_ids = {UUID(by_id[identifier]["attachment_id"]) for identifier in evidence_ids}
            if attachment_ids:
                active = self.session.scalars(
                    select(Attachment.id)
                    .where(Attachment.id.in_(attachment_ids), Attachment.trashed_at.is_(None))
                ).all()
                if set(active) != attachment_ids:
                    raise HTTPException(409, "引用的附件已移入回收站，请恢复附件或基于现有材料发起新评估")

            candidate["reviews"] = [
                row for row in candidate["reviews"] if row["requirement_item_id"] != item_id
            ]
            candidate["reviews"].append({
                **finding.model_dump(mode="json"), "reviewed_by": self.actor.name, "reviewed_at": changed,
            })

        for candidate in candidates.values():
            candidate["cached_matching"] = previous[candidate["quotation_version_id"]]
        return self._queue(source.project_id, snapshot, source.id)


def run_summary(run: EvaluationRun):
    return {
        "id": run.id, "parent_run_id": run.parent_run_id, "status": run.status,
        "created_by": run.created_by, "created_at": run.created_at, "snapshot_hash": run.snapshot_hash,
        "requirement_version": run.snapshot["requirement_version"],
        "candidate_count": len(run.snapshot["candidates"]),
    }


def run_detail(run: EvaluationRun):
    return {**run_summary(run), "snapshot": run.snapshot, "result": run.result, "error": run.error}
