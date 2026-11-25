import logging
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from threading import Event, Thread
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from app.core.security import Actor
from app.infra.object_store import LEGACY_BACKEND, OSS_BACKEND, OSS_PREFIX
from app.modules.approval.checkpoints import approval_checkpointer
from app.modules.approval.models import ApprovalTask
from app.modules.audit.events import record_event
from app.modules.audit.models import ProcurementEvent
from app.modules.compliance.models import PolicyClause, PolicyEmbedding, PolicyVersion, RiskDecision, RiskRun
from app.modules.documents.materials import lock_project
from app.modules.documents.models import Attachment, ParseJob
from app.modules.documents.parsers import PDF
from app.modules.evaluation.checkpoint_run import evaluation_lock
from app.modules.evaluation.models import EvaluationRun
from app.modules.operations.models import IdempotentWrite, OperationSample, TaskOutbox
from app.modules.procurement.gap_tasks import PREFIX as GAP_PREFIX
from app.modules.procurement.models import (
    Project, ProjectMember, ProjectPurge, Quotation, QuotationVersion, RequirementImport,
    RequirementItem, RequirementVersion,
)
from app.modules.procurement.requirement_imports import PREFIX as REQUIREMENT_PREFIX
from app.modules.procurement.schemas import TrashedProjectView
from app.modules.procurement.workflow_models import GapTask, ProjectWorkflow, ProjectWorkflowRevision


logger = logging.getLogger(__name__)
RETENTION = timedelta(days=15)
PROTECTED = "已有审批历史，按归档保留"
MAINTENANCE_INTERVAL = 30
LEASE = timedelta(minutes=5)


def utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def has_approval(project_id):
    return select(ApprovalTask.id).where(ApprovalTask.project_id == project_id).exists()


def trash_view(db, project):
    trashed_at = utc(project.trashed_at)
    job = db.get(ProjectPurge, project.id)
    retained = db.scalar(select(has_approval(project.id)))
    return TrashedProjectView.model_validate(project).model_copy(update={
        "trashed_at": trashed_at,
        "purge_at": None if retained else trashed_at + RETENTION,
        "retention_reason": PROTECTED if retained else None,
        "purge_requested_at": utc(job.requested_at) if job else None,
        "purge_retry_at": utc(job.next_run_at) if job and job.attempts and job.lease_token is None else None,
    })


def lock_recycled_project(db, project_id):
    scope = (Project.id == project_id, Project.trashed_at.is_not(None))
    if not lock_project(db, project_id, include_trashed=True):
        return None
    return db.scalar(select(Project).where(*scope).execution_options(populate_existing=True))


def request_purge(db, project_id, requested_by, now, *, expected=None, automatic=False):
    project = lock_recycled_project(db, project_id)
    if project is None or (expected is not None and utc(expected) != utc(project.trashed_at)):
        if automatic:
            return None
        raise HTTPException(409, "项目回收状态已变化，请刷新回收站")
    if db.scalar(select(has_approval(project.id))):
        if automatic:
            return None
        raise HTTPException(409, PROTECTED)
    if automatic and utc(project.trashed_at) + RETENTION > now:
        return None
    if db.get(ProjectPurge, project.id) is None:
        db.add(ProjectPurge(project_id=project.id, requested_by=requested_by, automatic=automatic,
                            requested_at=now, next_run_at=now))
        db.flush()
    return project


def enqueue_expired(engine, now, limit=20):
    with Session(engine) as db:
        project_ids = db.scalars(
            select(Project.id).outerjoin(ProjectPurge)
            .where(Project.trashed_at <= now - RETENTION, ProjectPurge.project_id.is_(None), ~has_approval(Project.id))
            .order_by(Project.trashed_at, Project.id).limit(limit)
        ).all()
    for project_id in project_ids:
        with Session(engine) as db:
            request_purge(db, project_id, "system", now, automatic=True)
            db.commit()


def prepare(db, project, job, now):
    project_id = project.id
    quotation_ids = select(Quotation.id).where(Quotation.project_id == project_id)
    version_ids = select(QuotationVersion.id).where(QuotationVersion.quotation_id.in_(quotation_ids))
    attachment_ids = select(Attachment.id).where(Attachment.quotation_version_id.in_(version_ids))
    policy_ids = select(PolicyVersion.id).where(PolicyVersion.project_id == project_id)
    clause_ids = select(PolicyClause.id).where(PolicyClause.policy_version_id.in_(policy_ids))
    risk_ids = select(RiskRun.id).where(RiskRun.project_id == project_id)
    evaluation_ids = select(EvaluationRun.id).where(EvaluationRun.project_id == project_id)
    requirement_ids = select(RequirementVersion.id).where(RequirementVersion.project_id == project_id)
    imports = RequirementImport.project_id == project_id
    leases = (
        (ParseJob, ParseJob.attachment_id.in_(attachment_ids)),
        (RequirementImport, imports),
        (EvaluationRun, EvaluationRun.project_id == project_id),
        (RiskRun, RiskRun.project_id == project_id),
    )
    if db.scalar(select(or_(*(select(1).where(scope, model.lease_token.is_not(None), model.lease_until > now).exists()
                              for model, scope in leases)))):
        # Let previously claimed work reach its checkpoint before removing its inputs.
        job.next_run_at = now + timedelta(seconds=MAINTENANCE_INTERVAL)
        return False

    resources = {}

    def queue_object(backend, prefix, key, **reference):
        resources[(backend, prefix, key)] = {"kind": "object", "backend": backend, "prefix": prefix, "key": key,
                                             **reference}

    for backend, key, media_type in db.execute(
        select(Attachment.storage_backend, Attachment.object_key, Attachment.media_type)
        .where(Attachment.quotation_version_id.in_(version_ids))
    ):
        queue_object(backend, OSS_PREFIX if backend != LEGACY_BACKEND else "", key,
                     reference_key=key, reference_backend=backend)
        if media_type == PDF:
            queue_object(OSS_BACKEND, OSS_PREFIX, key + ".mineru.zip", reference_key=key)
    for key in db.scalars(select(RequirementImport.object_key).where(imports)):
        queue_object(OSS_BACKEND, REQUIREMENT_PREFIX, key)
        queue_object(OSS_BACKEND, REQUIREMENT_PREFIX, key + ".mineru.zip")
    for task_id, history in db.execute(select(GapTask.id, GapTask.history).where(GapTask.project_id == project_id)):
        for entry in history:
            if document := entry.get("document"):
                queue_object(OSS_BACKEND, GAP_PREFIX, f"{project.organization_id}/{task_id}/{document['sha256']}.pdf")

    run_ids = db.scalars(evaluation_ids).all()
    job.resources = [*resources.values(), *({"kind": "checkpoint", "key": str(run_id)} for run_id in run_ids)]
    removed_outbox = (
        TaskOutbox.task_id.in_(attachment_ids), TaskOutbox.task_id.in_(risk_ids),
        TaskOutbox.task_id.in_(evaluation_ids), TaskOutbox.task_id.in_(select(RequirementImport.id).where(imports)),
    )
    db.execute(delete(TaskOutbox).where(or_(*removed_outbox)))
    db.execute(delete(OperationSample).where(or_(
        OperationSample.task_id.in_(attachment_ids), OperationSample.task_id.in_(risk_ids),
        OperationSample.task_id.in_(evaluation_ids), OperationSample.task_id.in_(select(RequirementImport.id).where(imports)),
    )))
    # Remove successful idempotency responses that could otherwise replay deleted project data.
    scope_ids = [project_id, *run_ids, *db.scalars(quotation_ids), *db.scalars(requirement_ids),
                 *db.scalars(attachment_ids), *db.scalars(risk_ids), *db.scalars(policy_ids)]
    for start in range(0, len(scope_ids), 100):
        ids = [str(value) for value in scope_ids[start:start + 100]]
        db.execute(delete(IdempotentWrite).where(IdempotentWrite.organization_id == project.organization_id, or_(
            IdempotentWrite.result["id"].as_string().in_(ids),
            *(IdempotentWrite.operation.endswith("/" + value) for value in ids),
            *(IdempotentWrite.operation.contains("/" + value + "/") for value in ids),
        )))

    for model, scope in (
        (ProjectWorkflowRevision, ProjectWorkflowRevision.project_id == project_id),
        (ProjectWorkflow, ProjectWorkflow.project_id == project_id),
        (GapTask, GapTask.project_id == project_id),
        (RiskDecision, RiskDecision.run_id.in_(risk_ids)),
        (RiskRun, RiskRun.project_id == project_id),
        (EvaluationRun, EvaluationRun.project_id == project_id),
        (PolicyEmbedding, PolicyEmbedding.clause_id.in_(clause_ids)),
        (PolicyClause, PolicyClause.policy_version_id.in_(policy_ids)),
        (PolicyVersion, PolicyVersion.project_id == project_id),
        (ParseJob, ParseJob.attachment_id.in_(attachment_ids)),
        (Attachment, Attachment.quotation_version_id.in_(version_ids)),
        (QuotationVersion, QuotationVersion.quotation_id.in_(quotation_ids)),
        (Quotation, Quotation.project_id == project_id),
        (RequirementItem, RequirementItem.requirement_version_id.in_(requirement_ids)),
        (RequirementVersion, RequirementVersion.project_id == project_id),
        (RequirementImport, imports),
        (ProcurementEvent, ProcurementEvent.project_id == project_id),
    ):
        db.execute(delete(model).where(scope))
    return True


def finish(db, project, job):
    actor = Actor(job.requested_by, "buyer", project.organization_id)
    record_event(db, actor, "PROJECT_PURGED", project.id,
                 detail={"source": "SCHEDULED" if job.automatic else "MANUAL"})
    db.execute(delete(ProjectMember).where(ProjectMember.project_id == project.id))
    db.delete(job)
    db.flush()
    db.delete(project)


def remove_resource(engine, storage, resource):
    if resource["kind"] == "checkpoint":
        if engine.dialect.name == "sqlite" and not engine.url.database:
            return
        with evaluation_lock(engine) as acquired:
            if not acquired:
                raise RuntimeError("评估检查点正在使用")
            with approval_checkpointer(engine, setup=True) as saver:
                saver.delete_thread("evaluation:" + resource["key"])
        return

    if key := resource.get("reference_key"):
        statement = select(Attachment.id).where(Attachment.object_key == key)
        if backend := resource.get("reference_backend"):
            statement = statement.where(Attachment.storage_backend == backend)
        with Session(engine) as db:
            if db.scalar(statement.limit(1)) is not None:
                return
    storage.remove(resource["key"], backend=resource["backend"], prefix=resource["prefix"])


def process_one(engine, storage, now):
    with Session(engine) as db:
        project_id = db.scalar(select(ProjectPurge.project_id).where(ProjectPurge.next_run_at <= now)
                               .order_by(ProjectPurge.next_run_at, ProjectPurge.project_id).limit(1))
        if project_id is None:
            return False
        project = lock_recycled_project(db, project_id)
        job = db.get(ProjectPurge, project_id)
        if project is None or job is None or utc(job.next_run_at) > now:
            return False
        if job.resources is None:
            if db.scalar(select(has_approval(project.id))):
                db.delete(job)
                db.commit()
                return True
            if not prepare(db, project, job, now):
                db.commit()
                return True
        if not job.resources:
            finish(db, project, job)
            db.commit()
            return True
        resource = job.resources[0]
        token = uuid4()
        job.lease_token, job.next_run_at = token, now + LEASE
        db.commit()

    try:
        remove_resource(engine, storage, resource)
    except Exception as exc:
        logger.warning("project_purge=%s cleanup_failed=%s", project_id, type(exc).__name__)
        failed = True
    else:
        failed = False
    with Session(engine) as db:
        job = db.get(ProjectPurge, project_id, with_for_update=True)
        if job is None or job.lease_token != token:
            return True
        if failed:
            job.attempts += 1
            job.next_run_at = now + timedelta(seconds=min(3600, 30 * 2 ** min(job.attempts, 7)))
        else:
            job.resources = job.resources[1:]
            job.attempts = 0
            job.next_run_at = now
        job.lease_token = None
        db.commit()
    return True


def run_maintenance(engine, storage, *, now=None, limit=30):
    timestamp = now or datetime.now(timezone.utc)
    enqueue_expired(engine, timestamp)
    for _ in range(limit):
        if not process_one(engine, storage, now or datetime.now(timezone.utc)):
            break


@contextmanager
def purge_scheduler(engine, storage):
    stop = Event()

    def run():
        while not stop.is_set():
            try:
                run_maintenance(engine, storage)
            except Exception as exc:
                logger.warning("Project recycle bin sweep failed (%s)", type(exc).__name__)
            stop.wait(MAINTENANCE_INTERVAL)

    worker = Thread(target=run, name="project-recycle-bin", daemon=True)
    worker.start()
    try:
        yield
    finally:
        stop.set()
        worker.join(timeout=5)
