import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.security import Actor
from app.infra.object_store import LEGACY_BACKEND, OSS_BACKEND, OSS_PREFIX
from app.modules.approval.models import ApprovalTask
from app.modules.audit.events import record_event
from app.modules.compliance.models import RiskRun
from app.modules.documents.materials import lock_project
from app.modules.documents.models import Attachment, AttachmentPurge, ParseJob
from app.modules.documents.parsers import PDF
from app.modules.evaluation.models import EvaluationRun
from app.modules.operations.models import OperationSample, TaskOutbox
from app.modules.procurement.models import Project, Quotation, QuotationVersion
from app.modules.procurement.workflow_models import GapTask


logger = logging.getLogger(__name__)


def utc_timestamp(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def reference_reasons(db, project_id, attachment_ids):
    remaining = {str(identifier) for identifier in attachment_ids}
    reasons = {}

    def retain(identifier, reason):
        if identifier in remaining:
            reasons[identifier] = reason
            remaining.remove(identifier)

    if remaining:
        snapshots = db.scalars(select(ApprovalTask.snapshot).where(ApprovalTask.project_id == project_id))
        for snapshot in snapshots:
            selected = snapshot.get("selected", {})
            for group in ("requirements", "risks"):
                for item in selected.get(group, []):
                    for evidence in item.get("evidence", []):
                        retain(evidence.get("attachment_id"), "审批证据仍引用此附件")
    for model, reason in (
        (RiskRun, "合同审查记录仍引用此附件"),
        (EvaluationRun, "供应商评估记录仍引用此附件"),
    ):
        if not remaining:
            break
        snapshots = db.scalars(select(model.snapshot).where(model.project_id == project_id))
        for snapshot in snapshots:
            for candidate in snapshot.get("candidates", []):
                for item in candidate.get("attachments", []):
                    retain(item.get("id"), reason)
                for evidence in candidate.get("evidence", []):
                    retain(evidence.get("attachment_id"), reason)
    if remaining:
        histories = db.scalars(select(GapTask.history).where(GapTask.project_id == project_id))
        for entries in histories:
            for item in entries:
                retain(item.get("attachment_id"), "补件记录仍引用此附件")
    return reasons


def attachment_resources(backend, key, media_type):
    if media_type == PDF:
        yield {"kind": "object", "backend": OSS_BACKEND, "prefix": OSS_PREFIX, "key": key + ".mineru.zip",
               "reference_key": key}
    yield {"kind": "object", "backend": backend, "prefix": "" if backend == LEGACY_BACKEND else OSS_PREFIX,
           "key": key, "reference_key": key, "reference_backend": backend}


def remove_object_if_unused(db, storage, resource):
    if key := resource.get("reference_key"):
        # Attachments already queued for irreversible deletion cannot become references again.
        pending = select(AttachmentPurge.attachment_id).where(AttachmentPurge.attachment_id == Attachment.id)
        statement = select(Attachment.id).where(Attachment.object_key == key, ~pending.exists())
        if backend := resource.get("reference_backend"):
            statement = statement.where(Attachment.storage_backend == backend)
        if db.scalar(statement.limit(1)) is not None:
            return
    storage.remove(resource["key"], backend=resource["backend"], prefix=resource["prefix"])


def process_attachment_purge(engine, storage, now):
    with Session(engine) as db:
        selected = db.execute(select(AttachmentPurge.attachment_id, Quotation.project_id).select_from(AttachmentPurge)
                              .join(Attachment, Attachment.id == AttachmentPurge.attachment_id)
                              .join(QuotationVersion, QuotationVersion.id == Attachment.quotation_version_id)
                              .join(Quotation, Quotation.id == QuotationVersion.quotation_id)
                              .where(AttachmentPurge.next_run_at <= now)
                              .order_by(AttachmentPurge.next_run_at, AttachmentPurge.attachment_id).limit(1)).first()
        if selected is None:
            return False
        attachment_id, project_id = selected
        if not lock_project(db, project_id, include_trashed=True):
            return False
        job = db.get(AttachmentPurge, attachment_id)
        if job is None or utc_timestamp(job.next_run_at) > now:
            return False
        attachment = db.get(Attachment, attachment_id)
        parse = db.get(ParseJob, attachment_id)
        if parse and parse.lease_token and parse.lease_until and utc_timestamp(parse.lease_until) > now:
            job.next_run_at = utc_timestamp(parse.lease_until)
            db.commit()
            return True

        # The durable request blocks restore and same-version re-upload. Keeping the project
        # lock through cleanup also serializes concurrent deletes, adoption, and parse writes.
        try:
            for resource in attachment_resources(attachment.storage_backend, attachment.object_key, attachment.media_type):
                remove_object_if_unused(db, storage, resource)
        except Exception as exc:
            logger.warning("attachment_purge=%s cleanup_failed=%s", attachment_id, type(exc).__name__)
            job.attempts += 1
            job.next_run_at = now + timedelta(seconds=min(3600, 30 * 2 ** min(job.attempts, 7)))
            db.commit()
            return True

        actor = Actor(job.requested_by, "buyer", db.get(Project, project_id).organization_id)
        record_event(db, actor, "ATTACHMENT_PURGED", attachment_id, project_id=project_id,
                     detail={"quotation_version_id": str(attachment.quotation_version_id)})
        db.execute(delete(TaskOutbox).where(TaskOutbox.task_id == attachment_id))
        db.execute(delete(OperationSample).where(OperationSample.task_id == attachment_id))
        db.execute(delete(ParseJob).where(ParseJob.attachment_id == attachment_id))
        db.delete(job)
        db.flush()
        db.delete(attachment)
        db.commit()
        return True
