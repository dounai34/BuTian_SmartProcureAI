from datetime import datetime, timedelta, timezone

from fastapi import APIRouter
from sqlalchemy import func, or_, select

from app.core.security import User
from app.infra.database import DB
from app.modules.approval.models import ApprovalReviewer, ApprovalTask
from app.modules.procurement.models import Project, ProjectMember
from app.modules.procurement.workflow_models import GapTask


router = APIRouter(prefix="/api/v1", tags=["工作台待办"])


@router.get("/inbox")
def inbox(db: DB, actor: User):
    access = (Project.organization_id == actor.organization_id, Project.trashed_at.is_(None),
              ProjectMember.principal == actor.name)
    membership = (ProjectMember.project_id == Project.id)
    role = func.coalesce(ProjectMember.role, actor.role)
    today = datetime.now(timezone(timedelta(hours=8))).date()
    gap_rows = db.execute(select(GapTask.id, GapTask.due_on, GapTask.status, GapTask.gap, Project.id, Project.name)
                          .join(Project).join(ProjectMember, membership).where(*access,
                              or_(
                                  (GapTask.assignee == actor.name) & (GapTask.status == "OPEN")
                                  & (GapTask.due_on <= today) & role.in_(("buyer", "requester")),
                                  (GapTask.status == "SUBMITTED") & (role == "buyer"),
                              )).order_by(GapTask.due_on, GapTask.id).limit(30))
    entries = [{"id": row[0], "project_id": row[4], "project": row[5],
                "title": row[3]["title"], "due_on": row[1], "target": "gaps",
                "kind": "GAP_REVIEW" if row[2] == "SUBMITTED" else "GAP_OVERDUE" if row[1] < today else "GAP_DUE"}
               for row in gap_rows]

    next_step = (select(ApprovalReviewer.task_id, func.min(ApprovalReviewer.step).label("step"))
                 .where(ApprovalReviewer.outcome.is_(None)).group_by(ApprovalReviewer.task_id).subquery())
    can_vote = select(ApprovalReviewer.task_id).join(
        next_step, (ApprovalReviewer.task_id == next_step.c.task_id) & (ApprovalReviewer.step == next_step.c.step)
    ).where(ApprovalReviewer.outcome.is_(None), ApprovalReviewer.principal == actor.name)
    approval_rows = db.execute(select(ApprovalTask.id, Project.id, Project.name).join(Project)
                               .join(ProjectMember, membership).where(*access, role == "approver",
                                   ApprovalTask.status == "PENDING", ApprovalTask.workflow_status == "WAITING",
                                   or_(ApprovalTask.approver == actor.name, ApprovalTask.id.in_(can_vote)),
                               ).order_by(ApprovalTask.created_at, ApprovalTask.id).limit(30))
    entries.extend({"id": row[0], "project_id": row[1], "project": row[2], "target": "approval",
                    "title": "采购比选待审批", "kind": "APPROVAL"} for row in approval_rows)
    return entries
