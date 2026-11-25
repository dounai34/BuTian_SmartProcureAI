from collections import defaultdict
from datetime import datetime, timedelta, timezone
from math import ceil
from uuid import UUID

from fastapi import APIRouter, Query, Request
from sqlalchemy import func, select

from app.core.security import Admin
from app.infra.database import DB
from app.modules.approval.models import ApprovalTask
from app.modules.compliance.models import RiskRun
from app.modules.compliance.import_models import PolicyImport
from app.modules.documents.models import Attachment, ParseJob
from app.modules.evaluation.models import EvaluationRun
from app.modules.operations.models import OperationSample, TaskOutbox, WorkerHeartbeat
from app.modules.operations.queue import QUEUES
from app.modules.procurement.models import Project, Quotation, QuotationVersion


router = APIRouter(prefix="/api/v1", tags=["运行监控"])


def status_counts(db, statement, column):
    return {status: count for status, count in db.execute(statement.group_by(column)) if status}


def age(now, timestamp):
    if not timestamp:
        return None
    normalized = timestamp if timestamp.tzinfo else timestamp.replace(tzinfo=timezone.utc)
    return max(0, int((now - normalized).total_seconds()))


@router.get("/operations")
def metrics(request: Request, db: DB, actor: Admin):
    now = datetime.now(timezone.utc)
    by_queue = {row.queue: row for row in db.scalars(select(WorkerHeartbeat))}
    pending = dict(db.execute(select(TaskOutbox.queue, func.count())
                              .where(TaskOutbox.dispatched_at.is_(None)).group_by(TaskOutbox.queue)).all())
    workers = []
    for queue in QUEUES:
        row = by_queue.get(queue)
        elapsed = age(now, row.seen_at if row else None)
        workers.append({"queue": queue, "last_seen_seconds": elapsed, "transport": row.transport if row else None,
                        "stale": elapsed is None or elapsed > 90, "pending_outbox": pending.get(queue, 0)})

    active_project = Project.trashed_at.is_(None)
    parses = (select(ParseJob.status, func.count()).join(Attachment)
              .join(QuotationVersion, Attachment.quotation_version_id == QuotationVersion.id)
              .join(Quotation).join(Project).where(active_project, Attachment.trashed_at.is_(None)))
    tasks = {"documents": status_counts(db, parses, ParseJob.status),
             "policy_import": status_counts(db, select(PolicyImport.status, func.count()), PolicyImport.status)}
    for name, model in (("evaluation", EvaluationRun), ("risk", RiskRun), ("approval", ApprovalTask)):
        status = model.workflow_status if model == ApprovalTask else model.status
        tasks[name] = status_counts(db, select(status, func.count()).join(Project).where(active_project), status)
    oldest = db.scalar(select(func.min(TaskOutbox.created_at)).where(TaskOutbox.dispatched_at.is_(None)))
    retrying = db.scalar(select(func.count()).select_from(ApprovalTask).join(Project)
                         .where(active_project, ApprovalTask.workflow_retry_at.is_not(None)))
    return {
        "redis_configured": bool(request.app.state.settings.redis_url), "observed_at": now,
        "workers": workers, "tasks": tasks, "oldest_outbox_seconds": age(now, oldest),
        "approval_retrying": retrying,
    }



@router.get("/operations/history")
def history(db: DB, actor: Admin, correlation: str | None = Query(None, min_length=32, max_length=32),
            task_id: UUID | None = None):
    statement = select(OperationSample).order_by(OperationSample.created_at.desc(), OperationSample.id.desc())
    if correlation or task_id:
        if correlation:
            statement = statement.where(OperationSample.trace_id == correlation)
        if task_id:
            statement = statement.where(OperationSample.task_id == task_id)
        return [{
            "stage": row.stage, "outcome": row.outcome, "duration_ms": row.duration_ms,
            "task_id": row.task_id, "trace_id": row.trace_id, "tokens": row.tokens, "created_at": row.created_at,
        } for row in db.scalars(statement.limit(200))]
    now = datetime.now(timezone.utc)
    groups = defaultdict(list)
    for row in db.scalars(statement.where(OperationSample.created_at >= now - timedelta(hours=24)).limit(5000)):
        groups[row.stage].append(row)
    return [{
        "stage": stage, "samples": len(rows),
        "p95_ms": sorted(row.duration_ms for row in rows)[ceil(len(rows) * 0.95) - 1],
        "tokens": sum(row.tokens for row in rows if row.tokens is not None) if any(row.tokens is not None for row in rows) else None,
        "failures": sum(row.outcome in {"FAILED", "RETRY"} or row.outcome.startswith("5") for row in rows),
    } for stage, rows in sorted(groups.items())]
