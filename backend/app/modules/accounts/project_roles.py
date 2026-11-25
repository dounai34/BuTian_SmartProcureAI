from fastapi import HTTPException
from sqlalchemy import func, select

from app.modules.procurement.models import Project, ProjectMember


def project_role(db, actor, project_id, *, include_trashed=False):
    stmt = (select(func.coalesce(ProjectMember.role, actor.role)).select_from(ProjectMember).join(Project)
            .where(Project.id == project_id, Project.organization_id == actor.organization_id,
                   ProjectMember.principal == actor.name))
    if not include_trashed:
        stmt = stmt.where(Project.trashed_at.is_(None))
    return db.scalar(stmt)


def require_project_role(db, actor, project_id, *roles, include_trashed=False):
    role = project_role(db, actor, project_id, include_trashed=include_trashed)
    if role is None:
        raise HTTPException(404, "找不到采购项目")
    if role not in roles:
        raise HTTPException(403, "当前项目角色无权执行此操作")
    return role


def require_resource_role(db, actor, model, identifier, *roles):
    project_id = db.scalar(select(model.project_id).where(model.id == identifier))
    return require_project_role(db, actor, project_id, *roles)
