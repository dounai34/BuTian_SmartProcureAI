from copy import deepcopy
from datetime import datetime, timezone
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.core.security import Actor
from app.modules.accounts.project_roles import require_project_role
from app.modules.audit.events import record_event
from app.modules.procurement.models import (
    Project, ProjectMember, ProjectPurge, Quotation, QuotationVersion, RequirementItem, RequirementVersion,
)
from app.modules.procurement.repository import ProcurementRepository
from app.modules.procurement.requirement_imports import draft_candidates, scoped_import
from app.modules.procurement.supplier_models import Supplier
from app.modules.procurement.schemas import (
    ItemFields, ProjectCreate, ProjectDetail, ProjectUpdate, ProjectView, QuotationCreate, QuotationVersionCreate, QuotationVoid,
    QuotationView, RequirementCreate, RequirementDraftUpdate, RequirementView,
)


def item_values(item: ItemFields):
    values = item.model_dump(include=set(ItemFields.model_fields))
    values["technical_criterion"] = item.technical_criterion.model_dump(mode="json") if item.technical_criterion else None
    return values


class ProcurementConflict(Exception):
    pass


class ProcurementNotFound(Exception):
    pass


class ProcurementService:
    def __init__(self, repository: ProcurementRepository):
        self.repository = repository
        self.session = repository.session

    def _project(self, project_id: UUID, actor: Actor, *, lock: bool = False):
        project = self.repository.get_project(project_id, actor.name, organization_id=actor.organization_id, lock=lock)
        if project is None:
            raise ProcurementNotFound("找不到采购项目")
        if lock and self.session.get_bind().dialect.name == "sqlite":
            # Acquire SQLite's write lock before reading mutable versions or allocating a version number.
            changed = self.session.scalar(update(Project).where(Project.id == project_id, Project.trashed_at.is_(None))
                                          .values(name=Project.name).returning(Project.id))
            if changed is None:
                raise ProcurementNotFound("找不到采购项目")
            self.session.refresh(project)
        return project

    def _commit(self, actor=None, action=None, resource=None, project_id=None, *, detail=None):
        try:
            if action:
                self.session.flush()
                record_event(self.session, actor, action, resource.id, project_id=project_id or resource.id, detail=detail)
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            raise ProcurementConflict("记录已存在或版本发生冲突，请刷新再试") from exc

    def list_projects(self, actor: Actor, *, trashed: bool = False):
        return self.repository.list_projects(actor.name, organization_id=actor.organization_id, trashed=trashed)

    def set_project_trashed(self, project_id: UUID, actor: Actor, *, trashed: bool):
        project = self.repository.get_project(project_id, actor.name, organization_id=actor.organization_id, lock=True, include_trashed=True)
        if project is None:
            raise ProcurementNotFound("找不到采购项目")
        if trashed:
            condition = Project.trashed_at.is_(None)
            timestamp = datetime.now(timezone.utc)
        else:
            pending = select(ProjectPurge.project_id).where(ProjectPurge.project_id == project_id)
            condition = Project.trashed_at.is_not(None) & ~pending.exists()
            timestamp = None
        changed = self.session.execute(update(Project).where(Project.id == project_id, condition).values(trashed_at=timestamp))
        if changed.rowcount:
            self._commit(actor, 'PROJECT_TRASHED' if trashed else 'PROJECT_RESTORED', project, project_id)
        elif not trashed and self.session.scalar(pending):
            raise ProcurementConflict("项目已进入彻底删除流程，无法恢复")

    def create_project(self, body: ProjectCreate, actor: Actor, *, assign_demo_buyer: bool):
        project = Project(**body.model_dump(), organization_id=actor.organization_id)
        members = {actor.name}
        if assign_demo_buyer:
            members.add("buyer-demo")
        project.members = [ProjectMember(principal=name) for name in members]
        self.session.add(project)
        self._commit(actor, 'PROJECT_CREATED', project)
        return project

    def update_project(self, project_id: UUID, body: ProjectUpdate, actor: Actor):
        project = self._project(project_id, actor, lock=True)
        require_project_role(self.session, actor, project_id, "buyer")
        if project.settings_revision != body.settings_revision:
            raise ProcurementConflict("项目资料已更新，请刷新后重新编辑")
        before = {"name": project.name, "category": project.category}
        after = {"name": body.name, "category": body.category}
        if before != after:
            project.settings_revision += 1
            if body.category != project.category:
                project.category_revision += 1
            project.name, project.category = body.name, body.category
            self._commit(actor, "PROJECT_SETTINGS_UPDATED", project, detail={"before": before, "after": after})
        return project

    def project_detail(self, project_id: UUID, actor: Actor):
        project = self._project(project_id, actor)
        return ProjectDetail(
            **ProjectView.model_validate(project).model_dump(),
            requirements=[
                RequirementView.model_validate(row)
                for row in self.repository.list_requirements(project_id)
            ],
            quotations=[
                QuotationView.model_validate(row)
                for row in self.repository.list_quotations(project_id)
            ],
        )

    def create_requirement(self, project_id: UUID, body: RequirementCreate, actor: Actor):
        self._project(project_id, actor, lock=True)
        sources = {}
        selected = {str(identifier) for item in body.items for identifier in item.excerpt_ids}
        due_date_source = None
        if bool(body.source_import_id) != bool(selected) or (body.due_date_excerpt_id and not body.source_import_id):
            raise HTTPException(422, "导入草稿必须引用本项目已解析需求书中的摘录")
        if body.source_import_id:
            imported = scoped_import(self.session, project_id, body.source_import_id)
            if imported.status != "READY":
                raise HTTPException(409, "需求书尚未解析完成")
            sources = {span["id"]: {"import_id": str(imported.id), "excerpt_id": span["id"],
                                    "filename": imported.filename, "page": span["page"]}
                       for span in imported.excerpts or []}
            if not selected <= sources.keys():
                raise HTTPException(422, "需求摘录必须属于所选原件")
            if body.due_date_excerpt_id:
                parsed = draft_candidates(imported.excerpts or [])
                if parsed["suggested_due_date"] != body.due_date or parsed["due_date_excerpt_id"] != str(body.due_date_excerpt_id):
                    raise HTTPException(422, "交付截止日期与所选原件摘录不一致")
                due_date_source = sources[str(body.due_date_excerpt_id)]
        version = RequirementVersion(
            project_id=project_id,
            version=self.repository.latest_requirement_number(project_id) + 1,
            due_date=body.due_date,
            due_date_source=due_date_source,
            constraints=body.constraints.model_dump(mode="json") if body.constraints else None,
        )
        version.items = [
            RequirementItem(position=index, **item_values(item),
                            source_refs=[sources[str(identifier)] for identifier in dict.fromkeys(item.excerpt_ids)] or None)
            for index, item in enumerate(body.items, start=1)
        ]
        self.session.add(version)
        self._commit(actor, 'REQUIREMENT_CREATED', version, project_id)
        return version

    def _locked_requirement(self, version_id: UUID, actor: Actor, *roles: str):
        version = self.repository.get_requirement_for_update(version_id, actor.name)
        if version is None:
            raise ProcurementNotFound("找不到需求版本")
        self._project(version.project_id, actor, lock=True)
        require_project_role(self.session, actor, version.project_id, *roles)
        self.session.refresh(version)
        return version

    def update_requirement(self, version_id: UUID, body: RequirementDraftUpdate, actor: Actor):
        version = self._locked_requirement(version_id, actor, "buyer", "requester")
        if version.published_at is not None:
            raise ProcurementConflict("需求已发布，可以复制为新草稿后调整")
        if version.draft_revision != body.draft_revision:
            raise ProcurementConflict("草稿已被更新，请刷新后重新编辑")

        existing = {item.id: item for item in version.items}
        if any(item.id is not None and item.id not in existing for item in body.items):
            raise HTTPException(422, "需求项必须属于当前草稿")
        if list(existing) != [item.id for item in body.items]:
            # Free the destination positions before reordering, so both databases enforce the same constraint.
            shift = max((row.position for row in existing.values()), default=0) + len(body.items)
            for row in existing.values():
                row.position += shift
            self.session.flush()

        items = []
        for position, item in enumerate(body.items, start=1):
            row = existing.get(item.id)
            values = item_values(item)
            if row is None:
                row = RequirementItem(**values)
            else:
                for field, value in values.items():
                    setattr(row, field, value)
                if not item.retain_sources:
                    row.source_refs = None
            row.position = position
            items.append(row)
        version.items = items
        if version.due_date != body.due_date:
            version.due_date_source = None
        version.due_date = body.due_date
        version.constraints = body.constraints.model_dump(mode="json") if body.constraints else None
        version.draft_revision += 1
        self._commit(actor, "REQUIREMENT_DRAFT_UPDATED", version, version.project_id,
                     detail={"draft_revision": version.draft_revision})
        return version

    def copy_requirement(self, version_id: UUID, actor: Actor):
        source = self._locked_requirement(version_id, actor, "buyer", "requester")
        if source.published_at is None:
            raise ProcurementConflict("请从已发布的需求版本创建修订草稿")
        draft = RequirementVersion(
            project_id=source.project_id, version=self.repository.latest_requirement_number(source.project_id) + 1,
            copied_from_version=source.version, due_date=source.due_date, due_date_source=deepcopy(source.due_date_source),
            constraints=deepcopy(source.constraints),
            items=[RequirementItem(position=row.position, source_refs=deepcopy(row.source_refs),
                                   **item_values(ItemFields.model_validate(row))) for row in source.items],
        )
        self.session.add(draft)
        self._commit(actor, "REQUIREMENT_DRAFT_COPIED", draft, source.project_id,
                     detail={"source_version_id": str(source.id), "source_version": source.version})
        return draft

    def publish(self, version_id: UUID, actor: Actor, draft_revision: int | None = None):
        version = self._locked_requirement(version_id, actor, "buyer")
        if draft_revision is not None and version.draft_revision != draft_revision:
            raise ProcurementConflict("草稿已更新，请重新查看再发布")
        if version.published_at is None:
            version.published_at = datetime.now(timezone.utc)
            version.published_by = actor.name
            self._commit(actor, 'REQUIREMENT_PUBLISHED', version, version.project_id)
        return version

    def create_quotation(self, project_id: UUID, body: QuotationCreate, actor: Actor):
        self._project(project_id, actor, lock=True)
        supplier = self.session.get(Supplier, body.supplier_id) if body.supplier_id else None
        if body.supplier_id and (supplier is None or supplier.organization_id != actor.organization_id):
            raise ProcurementNotFound("找不到本组织供应商")
        if supplier and any(row.supplier_id == supplier.id for row in self.repository.list_quotations(project_id)):
            raise ProcurementConflict("该供应商已在此项目登记报价")
        quotation = Quotation(project_id=project_id, supplier_name=supplier.name if supplier else body.supplier_name,
                              supplier_id=supplier.id if supplier else None)
        quotation.versions = [
            QuotationVersion(version=1, created_by=actor.name, **body.version.model_dump())
        ]
        self.session.add(quotation)
        self._commit(actor, 'QUOTATION_CREATED', quotation, project_id)
        return quotation

    def _locked_quotation(self, quotation_id: UUID, actor: Actor):
        quotation = self.repository.get_quotation_for_update(quotation_id, actor.name)
        if quotation is None:
            raise ProcurementNotFound("找不到报价")
        self._project(quotation.project_id, actor, lock=True)
        require_project_role(self.session, actor, quotation.project_id, "buyer")
        self.session.refresh(quotation)
        return quotation

    def void_quotation(self, quotation_id: UUID, body: QuotationVoid, actor: Actor):
        quotation = self._locked_quotation(quotation_id, actor)
        if quotation.versions[-1].id != body.version_id:
            raise ProcurementConflict("报价版本已更新，请刷新后再作废")
        if quotation.voided_at is not None:
            raise ProcurementConflict("该报价已作废")
        quotation.voided_at = datetime.now(timezone.utc)
        quotation.voided_by = actor.name
        quotation.void_reason = body.reason
        self._commit(actor, "QUOTATION_VOIDED", quotation, quotation.project_id,
                     detail={"version_id": str(body.version_id), "reason": body.reason})
        return quotation

    def revise_quotation(self, quotation_id: UUID, body: QuotationVersionCreate, actor: Actor):
        quotation = self._locked_quotation(quotation_id, actor)
        version = QuotationVersion(
            quotation_id=quotation.id, version=quotation.versions[-1].version + 1,
            created_by=actor.name, **body.model_dump(),
        )
        self.session.add(version)
        if quotation.voided_at is not None:
            quotation.voided_at = quotation.voided_by = quotation.void_reason = None
            self._commit(actor, "QUOTATION_RESUBMITTED", version, quotation.project_id,
                         detail={"quotation_id": str(quotation.id), "version": version.version})
        else:
            self._commit(actor, "QUOTATION_REVISED", version, quotation.project_id)
        return version
