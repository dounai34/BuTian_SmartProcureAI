from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from json import dumps
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.security import Actor
from app.modules.accounts.project_roles import project_role
from app.modules.accounts.organizations import Organization
from app.modules.audit.events import record_event
from app.modules.compliance.import_models import PolicyImport
from app.modules.compliance.models import PolicyClause, PolicyVersion, RiskDecision, RiskRun
from app.modules.compliance.retrieval import embedding_configuration
from app.modules.compliance.schemas import PolicyCreate, RiskCreate, RiskDecisionCreate
from app.modules.documents.materials import lock_materials
from app.modules.documents.models import Attachment, ParseJob
from app.modules.evaluation.matcher import model_configuration
from app.modules.evaluation.rules import REVIEWABLE_DOCUMENT_STATES
from app.modules.evaluation.service import EvaluationService
from app.modules.operations.queue import enqueue
from app.modules.procurement.repository import ProcurementRepository


LOCAL_ZONE = timezone(timedelta(hours=8))
MAX_CLAUSES = 40
MAX_SPANS = 100


def policy_view(policy: PolicyVersion):
    return {
        "id": policy.id, "code": policy.code, "title": policy.title, "source": policy.source,
        "import_id": policy.import_id,
        "scope": "PROJECT" if policy.project_id else "ORGANIZATION", "category": policy.category,
        "version": policy.version, "effective_from": policy.effective_from,
        "effective_until": policy.effective_until, "published_at": policy.published_at,
        "published_by": policy.published_by,
        "clauses": [
            {"id": clause.id, "number": clause.number, "title": clause.title, "text": clause.text, "required": clause.required, "source_refs": clause.source_refs or []}
            for clause in policy.clauses
        ],
    }


def run_view(run: RiskRun):
    return {
        "id": run.id, "evaluation_run_id": run.evaluation_run_id, "created_at": run.created_at,
        "created_by": run.created_by, "status": run.status, "snapshot_hash": run.snapshot_hash,
        "snapshot": run.snapshot, "result": run.result, "error": run.error,
    }


class ComplianceService:
    def __init__(self, session: Session, actor: Actor):
        self.db = session
        self.actor = actor
        self.projects = ProcurementRepository(session)

    def project(self, project_id: UUID, *, lock: bool = False):
        project = self.projects.get_project(project_id, self.actor.name, organization_id=self.actor.organization_id, lock=lock)
        if project is None:
            raise HTTPException(404, "找不到采购项目")
        if lock and self.db.get_bind().dialect.name == "sqlite":
            lock_materials(self.db, project_id)
        return project

    def policies(self, project_id: UUID):
        project = self.project(project_id)
        local = PolicyVersion.project_id == project_id
        if project_role(self.db, self.actor, project_id) != 'buyer':
            local = local & PolicyVersion.published_at.is_not(None)
        statement = select(PolicyVersion).where(or_(local, self._organization_scope(project) & PolicyVersion.published_at.is_not(None)))
        records = self.db.scalars(
            statement.order_by(PolicyVersion.code, PolicyVersion.version.desc()).limit(100)
        )
        return [policy_view(policy) for policy in records]

    def _organization_scope(self, project):
        return (PolicyVersion.organization_id == project.organization_id) & or_(PolicyVersion.category.is_(None), PolicyVersion.category == project.category)

    def organization_policies(self):
        return [policy_view(row) for row in self.db.scalars(select(PolicyVersion)
                .where(PolicyVersion.organization_id == self.actor.organization_id)
                .order_by(PolicyVersion.code, PolicyVersion.version.desc()))]

    def create_policy(self, project_id: UUID | None, body: PolicyCreate):
        organization_id = None
        if project_id:
            self.project(project_id, lock=True)
            scope = PolicyVersion.project_id == project_id
        else:
            organization_id = self.actor.organization_id
            self.db.get(Organization, organization_id, with_for_update=True)
            scope = PolicyVersion.organization_id == organization_id
        latest = self.db.scalar(
            select(func.max(PolicyVersion.version))
            .where(scope, PolicyVersion.code == body.code)
        ) or 0
        policy = PolicyVersion(
            **body.model_dump(exclude={"clauses"}), project_id=project_id, organization_id=organization_id,
            version=latest + 1, created_by=self.actor.name,
        )
        imported = None
        if policy.import_id:
            imported = self.db.scalar(select(PolicyImport).where(PolicyImport.id == policy.import_id,
                                      PolicyImport.organization_id == organization_id, PolicyImport.status == 'READY'))
            if imported is None:
                raise HTTPException(422, '请选择本组织已完成解析的制度文件')
        source = {row['id']: row for row in imported.excerpts} if imported else {}
        policy.clauses = []
        for position, clause in enumerate(body.clauses, start=1):
            refs = list(dict.fromkeys(map(str, clause.excerpt_ids)))
            if (imported and not refs) or any(ref not in source for ref in refs):
                raise HTTPException(422, '导入条款须引用当前制度 PDF 的解析摘录')
            policy.clauses.append(PolicyClause(position=position, **clause.model_dump(exclude={'excerpt_ids'}),
                                  source_refs=[{'id': ref, 'page': source[ref]['page']} for ref in refs]))
        self.db.add(policy)
        try:
            self.db.flush()
            record_event(self.db, self.actor, 'POLICY_CREATED', policy.id, project_id=project_id,
                         detail={'code': policy.code, 'version': policy.version})
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            raise HTTPException(409, "制度版本已变化，请重新提交") from exc
        return policy_view(policy)

    def publish(self, policy_id: UUID, *, organization=False, confirmed=False):
        policy = self.db.get(PolicyVersion, policy_id)
        if policy is None or (organization and policy.organization_id != self.actor.organization_id) or (not organization and policy.project_id is None):
            raise HTTPException(404, '找不到制度版本')
        if policy.import_id and not confirmed and policy.published_at is None:
            raise HTTPException(422, '请对照 PDF 原件校对后确认发布')
        if organization:
            self.db.get(Organization, self.actor.organization_id, with_for_update=True)
        else:
            self.project(policy.project_id, lock=True)
        result = self.db.execute(
            update(PolicyVersion).where(PolicyVersion.id == policy_id, PolicyVersion.published_at.is_(None))
            .values(published_at=datetime.now(timezone.utc), published_by=self.actor.name)
        )
        if result.rowcount:
            record_event(self.db, self.actor, 'POLICY_PUBLISHED', policy.id, project_id=policy.project_id,
                         detail={'code': policy.code, 'version': policy.version, 'category': policy.category})
        self.db.commit()
        self.db.refresh(policy)
        return policy_view(policy)

    def _applicable_clauses(self, project_id: UUID, as_of: date):
        project = self.project(project_id)
        published = self.db.scalars(
            select(PolicyVersion)
            .where(
                or_(PolicyVersion.project_id == project_id, PolicyVersion.organization_id == project.organization_id),
                PolicyVersion.published_at.is_not(None),
                PolicyVersion.effective_from <= as_of,
            )
            .order_by(PolicyVersion.code, PolicyVersion.version.desc())
        )
        clauses = []
        seen = set()
        for policy in published:
            key = (policy.project_id, policy.code)
            if key in seen:
                continue
            # A superseded version does not come back into effect when its successor expires.
            seen.add(key)
            if policy.category is not None and policy.category != project.category:
                continue
            if policy.effective_until is not None and policy.effective_until < as_of:
                continue
            clauses.extend({
                "id": str(clause.id), "number": clause.number, "title": clause.title, "text": clause.text,
                "policy_id": str(policy.id), "policy_code": policy.code, "policy_title": policy.title,
                "policy_version": policy.version, "source": policy.source,
                **({'source_refs': clause.source_refs, 'import_id': str(policy.import_id)} if policy.import_id else {}),
                **({"required": clause.required, "scope": "ORGANIZATION"} if policy.organization_id else
                   {"required": False} if not clause.required else {}),
            } for clause in policy.clauses)
        if not clauses:
            raise HTTPException(409, "基准日没有适用制度，请先发布制度版本")
        if len(clauses) > MAX_CLAUSES:
            raise HTTPException(422, f"单次审查最多支持 {MAX_CLAUSES} 条适用条文")
        return clauses

    def list_runs(self, project_id: UUID):
        self.project(project_id)
        rows = self.db.execute(
            select(RiskRun.id, RiskRun.evaluation_run_id, RiskRun.created_at, RiskRun.status)
            .where(RiskRun.project_id == project_id)
            .order_by(RiskRun.created_at.desc(), RiskRun.id.desc()).limit(30)
        ).mappings()
        return [dict(row) for row in rows]

    def get_run(self, run_id: UUID):
        run = self.db.get(RiskRun, run_id)
        if run is None:
            raise HTTPException(404, "找不到风险审查记录")
        self.project(run.project_id)
        return run

    def start(self, project_id: UUID, body: RiskCreate):
        project = self.project(project_id)
        lock_materials(self.db, project_id)
        self.db.refresh(project)
        source = EvaluationService(self.db, self.actor).get_run(body.evaluation_run_id)
        if source.project_id != project_id or source.status != "COMPLETED":
            raise HTTPException(409, "请选择当前项目中已完成的供应商评估")
        if project.category_revision != source.snapshot.get("category_revision", 1):
            raise HTTPException(409, "项目品类已变化，请先重新评估")
        quotes = self.projects.list_quotations(project_id, active_only=True)
        current = {str(quote.versions[-1].id) for quote in quotes}
        captured = {row["quotation_version_id"] for row in source.snapshot["candidates"]}
        if current != captured:
            raise HTTPException(409, "有效报价已变化，请先重新评估")

        model = model_configuration() if body.use_model else None
        embedding = embedding_configuration() if body.use_model and self.db.bind.dialect.name == "postgresql" else None
        if body.use_model and model is None and embedding is None:
            raise HTTPException(422, "当前未配置可用的模型或向量服务，可使用本地条文检索")
        as_of = body.as_of or datetime.now(LOCAL_ZONE).date()
        now = datetime.now(timezone.utc)
        clauses = self._applicable_clauses(project_id, as_of)
        candidates = {
            UUID(row["quotation_version_id"]): {
                "quotation_version_id": row["quotation_version_id"], "supplier_name": row["supplier_name"],
                "version": row["version"], "attachments": [], "evidence": [],
            }
            for row in source.snapshot["candidates"]
        }

        # Load selected contract versions at review time. Quote membership stays pinned to the evaluation.
        selected = set(body.attachment_ids)
        found = set()
        if selected:
            rows = self.db.execute(
                select(Attachment, ParseJob).join(ParseJob)
                .where(
                    Attachment.id.in_(selected), Attachment.quotation_version_id.in_(candidates),
                    Attachment.trashed_at.is_(None), ParseJob.status.in_(REVIEWABLE_DOCUMENT_STATES),
                    Attachment.purpose.is_distinct_from("QUOTATION"),
                )
                .order_by(Attachment.created_at.desc(), Attachment.id)
            )
            for attachment, job in rows:
                found.add(attachment.id)
                candidate = candidates[attachment.quotation_version_id]
                candidate["attachments"].append({"id": str(attachment.id), "name": attachment.name})
                remaining = MAX_SPANS - len(candidate["evidence"])
                for span in (job.evidence or [])[:remaining]:
                    candidate["evidence"].append({
                        **span, "attachment_id": str(attachment.id), "filename": attachment.name,
                        "media_type": attachment.media_type,
                    })
        if found != selected:
            raise HTTPException(422, "所选材料须为已解析的合同或历史附件，属于本次评估且未移入回收站")

        snapshot = {
            "captured_at": now.isoformat(), "as_of": as_of.isoformat(), "retrieval_version": "m4-1",
            "project_category": project.category, "category_revision": project.category_revision,
            "model": model.profile() if model else None, "embedding": embedding.profile() if embedding else None,
            "clauses": clauses, "candidates": list(candidates.values()),
        }
        run = RiskRun(
            project_id=project_id, evaluation_run_id=source.id, created_by=self.actor.name, created_at=now,
            snapshot=snapshot, snapshot_hash=sha256(dumps(snapshot, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
            status="QUEUED",
        )
        self.db.add(run)
        self.db.flush()
        enqueue(self.db, "evaluation", "risk", run.id)
        record_event(self.db, self.actor, "RISK_STARTED", run.id, project_id=project_id,
                     detail={"snapshot_hash": run.snapshot_hash})
        self.db.commit()
        return run_view(run)

    def detail(self, run_id: UUID):
        run = self.get_run(run_id)
        rows = self.db.scalars(
            select(RiskDecision).where(RiskDecision.run_id == run.id)
            .order_by(RiskDecision.reviewed_at, RiskDecision.id)
        )
        return {**run_view(run), "decisions": [decision_view(row) for row in rows]}

    def decide(self, run_id: UUID, body: RiskDecisionCreate):
        run = self.get_run(run_id)
        self.project(run.project_id, lock=True)
        if run.status != "COMPLETED":
            raise HTTPException(409, "请等待风险审查完成")
        candidate = next((row for row in run.snapshot["candidates"]
                          if row["quotation_version_id"] == str(body.quotation_version_id)), None)
        clauses = {row["id"] for row in run.snapshot["clauses"]}
        if candidate is None or str(body.clause_id) not in clauses:
            raise HTTPException(422, "供应商和制度条文必须属于本次审查")
        evidence = {row["id"]: row for row in candidate["evidence"]}
        identifiers = [str(identifier) for identifier in body.evidence_ids]
        if not set(identifiers).issubset(evidence):
            raise HTTPException(422, "合同证据必须属于该供应商的冻结材料")
        attachment_ids = {UUID(evidence[identifier]["attachment_id"]) for identifier in identifiers}
        if attachment_ids:
            active = set(self.db.scalars(
                select(Attachment.id).where(Attachment.id.in_(attachment_ids), Attachment.trashed_at.is_(None))
            ))
            if active != attachment_ids:
                raise HTTPException(409, "引用附件已移入回收站，请先恢复原件")
        decision = RiskDecision(
            run_id=run.id, quotation_version_id=body.quotation_version_id, clause_id=body.clause_id,
            verdict=body.verdict, evidence_ids=identifiers, note=body.note, reviewed_by=self.actor.name,
        )
        self.db.add(decision)
        self.db.flush()
        record_event(self.db, self.actor, 'RISK_REVIEWED', decision.id, project_id=run.project_id,
                     detail={'run_id': str(run.id), 'clause_id': str(body.clause_id), 'verdict': body.verdict})
        self.db.commit()
        return decision_view(decision)


def decision_view(decision: RiskDecision):
    return {
        "id": decision.id, "quotation_version_id": decision.quotation_version_id, "clause_id": decision.clause_id,
        "verdict": decision.verdict, "evidence_ids": decision.evidence_ids, "note": decision.note,
        "reviewed_by": decision.reviewed_by, "reviewed_at": decision.reviewed_at,
    }
