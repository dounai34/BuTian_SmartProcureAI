from uuid import UUID

from sqlalchemy import func, select

from app.modules.accounts.organizations import DEFAULT_ORGANIZATION
from sqlalchemy.orm import Session

from app.modules.procurement.models import Project, ProjectMember, Quotation, RequirementVersion


class ProcurementRepository:
    def __init__(self, session: Session):
        self.session = session

    def list_projects(self, principal: str, *, organization_id=DEFAULT_ORGANIZATION, trashed: bool = False):
        statement = select(Project).join(ProjectMember).where(
            ProjectMember.principal == principal, Project.organization_id == organization_id,
        )
        if trashed:
            statement = statement.where(Project.trashed_at.is_not(None)).order_by(Project.trashed_at.desc())
        else:
            statement = statement.where(Project.trashed_at.is_(None)).order_by(Project.created_at.desc())
        return self.session.scalars(statement.order_by(Project.id)).all()

    def get_project(self, project_id: UUID, principal: str, *, organization_id=DEFAULT_ORGANIZATION,
                    lock: bool = False, include_trashed: bool = False):
        statement = (
            select(Project)
            .join(ProjectMember)
            .where(Project.id == project_id, ProjectMember.principal == principal, Project.organization_id == organization_id)
        )
        if not include_trashed:
            statement = statement.where(Project.trashed_at.is_(None))
        if lock:
            statement = statement.with_for_update(of=Project).execution_options(populate_existing=True)
        return self.session.scalar(statement)

    def list_requirements(self, project_id: UUID):
        return self.session.scalars(
            select(RequirementVersion)
            .where(RequirementVersion.project_id == project_id)
            .order_by(RequirementVersion.version.desc())
        ).all()

    def latest_requirement_number(self, project_id: UUID):
        return self.session.scalar(
            select(func.max(RequirementVersion.version)).where(RequirementVersion.project_id == project_id)
        ) or 0

    def get_requirement_for_update(self, version_id: UUID, principal: str):
        return self.session.scalar(
            select(RequirementVersion)
            .join(ProjectMember, ProjectMember.project_id == RequirementVersion.project_id)
            .where(RequirementVersion.id == version_id, ProjectMember.principal == principal)
            .with_for_update(of=RequirementVersion)
        )

    def list_quotations(self, project_id: UUID, *, active_only: bool = False, limit: int | None = None):
        statement = select(Quotation).where(Quotation.project_id == project_id)
        if active_only:
            statement = statement.where(Quotation.voided_at.is_(None))
        return self.session.scalars(statement.order_by(Quotation.supplier_name, Quotation.id).limit(limit)).all()

    def get_quotation_for_update(self, quotation_id: UUID, principal: str):
        return self.session.scalar(
            select(Quotation)
            .join(ProjectMember, ProjectMember.project_id == Quotation.project_id)
            .where(Quotation.id == quotation_id, ProjectMember.principal == principal)
            .with_for_update(of=Quotation)
        )
