from sqlalchemy import exists, or_, select

from app.modules.approval.models import ApprovalReviewer, ApprovalTask


def assignments(db, task_id):
    return list(db.scalars(select(ApprovalReviewer).where(ApprovalReviewer.task_id == task_id)
                          .order_by(ApprovalReviewer.step, ApprovalReviewer.principal)))


def waiting(rows):
    remaining = [row for row in rows if row.outcome is None]
    return [row for row in remaining if row.step == remaining[0].step]


def pending_assignment(principal):
    return or_(ApprovalTask.approver == principal, exists().where(
        ApprovalReviewer.task_id == ApprovalTask.id,
        ApprovalReviewer.principal == principal, ApprovalReviewer.outcome.is_(None),
    ))


def reviewer_views(rows):
    return [{"actor": row.principal, "step": row.step, "outcome": row.outcome, "reason": row.reason,
             "decided_at": row.decided_at} for row in rows]
