from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select, update

from app.modules.documents.models import Attachment, ParseJob
from app.infra.object_store import OSS_BACKEND
from app.modules.operations.queue import enqueue
from app.modules.procurement.models import Project
from app.modules.procurement.workflow_models import ProjectWorkflow


MaterialPurpose = Literal["QUOTATION", "CONTRACT"]
PARSING = {"QUEUED", "SUBMITTED", "RUNNING"}


def lock_project(db, project_id, *, include_trashed=False):
    scope = [Project.id == project_id]
    if not include_trashed:
        scope.append(Project.trashed_at.is_(None))
    sqlite = db.get_bind().dialect.name == "sqlite"
    if sqlite:
        statement = update(Project).where(*scope).values(
            name=Project.name,
        ).returning(Project.id)
    else:
        statement = select(Project.id).where(*scope).with_for_update()
    return db.scalar(statement) is not None


def lock_materials(db, project_id):
    if not lock_project(db, project_id):
        raise HTTPException(404, "找不到采购项目")


def register_material(db, version_id, name, content, digest, media_type, key, purpose):
    attachment = Attachment(quotation_version_id=version_id, name=name, media_type=media_type,
                            size=len(content), sha256=digest, object_key=key, storage_backend=OSS_BACKEND, purpose=purpose)
    db.add(attachment)
    db.flush()
    now = datetime.now(timezone.utc)
    job = ParseJob(attachment_id=attachment.id, status="QUEUED", next_run_at=now, deadline=now + timedelta(minutes=30))
    db.add(job)
    enqueue(db, "documents", "parse", attachment.id)
    return attachment, job


def latest_materials(db, version_ids):
    return db.execute(select(Attachment, ParseJob).join(ParseJob).where(
        Attachment.quotation_version_id.in_(version_ids), Attachment.trashed_at.is_(None),
    )).all()


def quotation_materials(rows, snapshot):
    captured = {UUID(item["id"]): item["status"] for supplier in snapshot["candidates"]
                for item in supplier.get("attachments", [])}
    current = {attachment.id: job.status for attachment, job in rows if attachment.purpose != "CONTRACT"}
    return current != captured


def unfinished_quotation(rows):
    return any(attachment.purpose == "QUOTATION" and job.status not in {"READY", "NEEDS_REVIEW"}
               for attachment, job in rows)


def contract_materials(rows):
    return {attachment.id: job.status for attachment, job in rows if attachment.purpose == "CONTRACT"}


def contract_changes(rows, risk_snapshot, candidate_id=None):
    required = {attachment.id for attachment, _ in rows if attachment.purpose == "CONTRACT"
                and (candidate_id is None or attachment.quotation_version_id == candidate_id)}
    picked = {UUID(file["id"]) for candidate in risk_snapshot["candidates"] for file in candidate.get("attachments", [])
              if candidate_id is None or UUID(candidate["quotation_version_id"]) == candidate_id}
    active = {attachment.id for attachment, _ in rows}
    return bool(required - picked or picked - active)


def wake_returned_workflow(db, project_id):
    db.execute(update(ProjectWorkflow).where(
        ProjectWorkflow.project_id == project_id, ProjectWorkflow.stage.in_(("RETURNED", "REJECTED", "STALE")),
    ).values(next_run_at=datetime.now(timezone.utc)))
