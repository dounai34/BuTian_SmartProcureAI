import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from time import monotonic, sleep
from uuid import UUID, uuid4

import httpx
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.infra.database import make_engine
from app.infra.object_store import StorageConfigurationError, make_storage
from app.modules.documents.mineru import MinerU
from app.modules.compliance.import_worker import process_import
from app.modules.documents.materials import lock_project
from app.modules.procurement.models import RequirementImport
from app.modules.procurement.project_purge import purge_scheduler
from app.modules.procurement.requirement_imports import PREFIX as REQUIREMENT_PREFIX
from app.modules.documents.models import Attachment, ParseJob
from app.modules.documents.parsers import PDF, ParseError, parse_mineru, parse_xlsx
from app.modules.operations.queue import TaskQueue
from app.modules.operations.telemetry import load_trace, record
from app.modules.procurement.models import Project, Quotation, QuotationVersion


ACTIVE = ("QUEUED", "SUBMITTED")
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Claim:
    attachment_id: UUID
    project_id: UUID
    token: UUID
    provider_id: str | None
    attempts: int
    deadline: datetime
    key: str
    storage_backend: str
    media_type: str


def claim_next(engine) -> Claim | None:
    now = datetime.now(timezone.utc)
    available = (
        ParseJob.status.in_(ACTIVE),
        ParseJob.next_run_at <= now,
        or_(ParseJob.lease_until.is_(None), ParseJob.lease_until <= now),
    )
    with Session(engine) as db:
        row = db.execute(
            select(ParseJob, Attachment, Project.id).join(Attachment)
            .join(QuotationVersion, Attachment.quotation_version_id == QuotationVersion.id)
            .join(Quotation).join(Project)
            .where(*available, Attachment.trashed_at.is_(None), Project.trashed_at.is_(None))
            .order_by(ParseJob.next_run_at).limit(1)
        ).first()
        if row is None:
            return None
        job, attachment, project_id = row
        if not lock_project(db, project_id):
            return None
        token = uuid4()
        count = db.execute(
            update(ParseJob).where(
                ParseJob.attachment_id == job.attachment_id,
                *available,
                select(Attachment.id)
                .where(Attachment.id == ParseJob.attachment_id, Attachment.trashed_at.is_(None))
                .exists(),
            )
            .values(lease_token=token, lease_until=now + timedelta(minutes=5))
            .execution_options(synchronize_session=False)
        ).rowcount
        if count != 1:
            return None
        claim = Claim(
            attachment.id, project_id, token, job.provider_id, job.attempts,
            job.deadline.replace(tzinfo=timezone.utc) if job.deadline.tzinfo is None else job.deadline,
            attachment.object_key, attachment.storage_backend, attachment.media_type,
        )
        db.commit()
        return claim


def finish(engine, claim: Claim, **changes):
    with Session(engine) as db:
        db.execute(
            update(ParseJob)
            .where(ParseJob.attachment_id == claim.attachment_id, ParseJob.lease_token == claim.token)
            .values(lease_token=None, lease_until=None, **changes)
        )
        db.commit()


def archive_parse_result(engine, storage, claim, archive):
    with Session(engine) as db:
        if lock_project(db, claim.project_id, include_trashed=True) and db.scalar(
            select(ParseJob.attachment_id).where(
                ParseJob.attachment_id == claim.attachment_id, ParseJob.lease_token == claim.token,
            )
        ):
            storage.put(f"{claim.key}.mineru.zip", archive, "application/zip")


def process_one(engine, storage, mineru: MinerU | None) -> bool:
    claim = claim_next(engine)
    if claim is None:
        return False
    now = datetime.now(timezone.utc)
    started = monotonic()
    try:
        if now >= claim.deadline:
            raise ParseError("解析已超时，可从附件列表重试")
        if claim.media_type == PDF:
            if mineru is None:
                raise ParseError("Worker 未配置 MinerU 令牌，配置并重启后可重试")
            storage.check_write_configuration()
            if claim.provider_id is None:
                batch_id = mineru.submit(claim.attachment_id, storage.get(claim.key, backend=claim.storage_backend))
                finish(engine, claim, status="SUBMITTED", provider_id=batch_id, next_run_at=now + timedelta(seconds=5))
                return True
            result = mineru.poll(claim.provider_id, claim.attachment_id)
            if result is None:
                finish(engine, claim, next_run_at=now + timedelta(seconds=8))
                return True
            payload, archive = result
            evidence, fields = parse_mineru(claim.attachment_id, payload)
            archive_parse_result(engine, storage, claim, archive)
        else:
            evidence, fields = parse_xlsx(claim.attachment_id, storage.get(claim.key, backend=claim.storage_backend))

        status = "READY" if all(field["status"] == "EXTRACTED" for field in fields) else "NEEDS_REVIEW"
        finish(engine, claim, status=status, evidence=evidence, fields=fields, error=None)
    except (ParseError, StorageConfigurationError) as exc:
        finish(engine, claim, status="FAILED", error=str(exc))
    except (httpx.TransportError, httpx.HTTPStatusError) as exc:
        retryable = isinstance(exc, httpx.TransportError) or exc.response.status_code in (429, 500, 502, 503, 504)
        if retryable and claim.attempts < 3:
            finish(
                engine, claim, attempts=claim.attempts + 1,
                next_run_at=now + timedelta(seconds=min(60, 5 * 2**claim.attempts)),
            )
        else:
            finish(engine, claim, status="FAILED", error="MinerU 请求失败，请检查服务、凭据或网络后重试")
    except Exception as exc:
        logger.warning("Attachment %s failed (%s)", claim.attachment_id, type(exc).__name__)
        finish(engine, claim, status="FAILED", error="无法读取原件或标准化解析结果，请检查文件与存储后重试")
    finally:
        with Session(engine) as db:
            correlation = load_trace(db, "parse", claim.attachment_id)
            job = db.get(ParseJob, claim.attachment_id)
        record(engine, "document_parse", started, job.status if job else "MISSING", task_id=claim.attachment_id, correlation=correlation)
        logger.info("job=document_parse task_id=%s duration_ms=%d", claim.attachment_id, (monotonic() - started) * 1000)
    return True


def main():
    logging.basicConfig(level=logging.INFO)
    settings = Settings.from_environment()
    engine = make_engine(settings.database_url)
    queue = TaskQueue(engine, "documents", settings.redis_url, settings.queue_namespace)
    storage = make_storage()
    token = os.getenv("MINERU_API_TOKEN", "").strip()
    with (queue.run(), purge_scheduler(engine, make_storage()),
          httpx.Client(timeout=httpx.Timeout(45, connect=10), follow_redirects=False) as client):
        mineru = MinerU(token, client) if token else None
        logger.info("Quotation document worker started")
        while True:
            try:
                quotation = process_one(engine, storage, mineru)
                policy = process_import(engine, storage, mineru)
                requirement = process_import(engine, storage, mineru, model=RequirementImport, prefix=REQUIREMENT_PREFIX)
                if not quotation and not policy and not requirement:
                    queue.wait()
            except Exception as exc:
                logger.warning("Document queue temporarily unavailable (%s)", type(exc).__name__)
                sleep(5)


if __name__ == "__main__":
    main()
