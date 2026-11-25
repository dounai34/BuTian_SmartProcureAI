import logging
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from uuid import uuid4

import httpx
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.modules.compliance.import_models import PolicyImport
from app.modules.compliance.imports import PREFIX
from app.modules.documents.materials import lock_project
from app.modules.documents.parsers import ParseError, parse_mineru
from app.modules.procurement.models import Project, RequirementImport


logger = logging.getLogger(__name__)


def process_import(engine, storage, mineru, *, model=PolicyImport, prefix=PREFIX):
    now = datetime.now(timezone.utc)
    available = (model.status.in_(("QUEUED", "SUBMITTED")), model.next_run_at <= now,
                 or_(model.lease_until.is_(None), model.lease_until <= now))
    with Session(engine) as db:
        statement = select(model).where(*available).order_by(model.next_run_at, model.id).limit(1)
        if model is RequirementImport:
            statement = statement.join(Project).where(Project.trashed_at.is_(None))
        else:
            statement = statement.with_for_update(skip_locked=True)
        row = db.scalar(statement)
        if not row:
            return False
        project_id = row.project_id if model is RequirementImport else None
        if project_id is not None and not lock_project(db, project_id):
            return False
        token = uuid4()
        if not db.execute(update(model).where(model.id == row.id, *available)
                          .values(lease_token=token, lease_until=now + timedelta(minutes=5))
                          .execution_options(synchronize_session=False)).rowcount:
            return False
        run_id, provider, key, digest, attempts = row.id, row.provider_id, row.object_key, row.sha256, row.attempts
        deadline = row.deadline if row.deadline.tzinfo else row.deadline.replace(tzinfo=timezone.utc)
        db.commit()
    values = {"next_run_at": now + timedelta(seconds=6)}
    try:
        if now >= deadline:
            raise ParseError("PDF 解析超时")
        if mineru is None:
            raise ParseError("文档 Worker 未配置 MinerU")
        if not provider:
            raw = storage.get(key, prefix=prefix)
            if sha256(raw).hexdigest() != digest:
                raise ParseError("PDF 原件完整性校验失败")
            values.update(status="SUBMITTED", provider_id=mineru.submit(run_id, raw))
        else:
            result = mineru.poll(provider, run_id)
            if result is not None:
                evidence, _ = parse_mineru(run_id, result[0])
                if not evidence:
                    raise ParseError("PDF 未提取到可校对的文字")
                if project_id is None:
                    storage.put(key + ".mineru.zip", result[1], "application/zip", prefix=prefix)
                else:
                    with Session(engine) as db:
                        if lock_project(db, project_id, include_trashed=True) and db.scalar(
                            select(model.id).where(model.id == run_id, model.lease_token == token)
                        ):
                            storage.put(key + ".mineru.zip", result[1], "application/zip", prefix=prefix)
                values.update(status="READY", excerpts=evidence, error=None)
    except (httpx.TransportError, httpx.HTTPStatusError) as exc:
        retryable = isinstance(exc, httpx.TransportError) or exc.response.status_code in {429, 500, 502, 503, 504}
        if retryable and attempts < 3:
            values.update(attempts=attempts + 1, next_run_at=now + timedelta(seconds=8 * 2**attempts))
        else:
            values.update(status="FAILED", error="MinerU 暂不可用，请重试")
    except ParseError as exc:
        values.update(status="FAILED", error=str(exc))
    except Exception as exc:
        logger.warning("policy_import=%s error_type=%s", run_id, type(exc).__name__)
        values.update(status="FAILED", error="无法读取或保存 PDF 解析结果")
    with Session(engine) as db:
        db.execute(update(model).where(model.id == run_id, model.lease_token == token)
                   .values(lease_token=None, lease_until=None, **values))
        db.commit()
    return True
