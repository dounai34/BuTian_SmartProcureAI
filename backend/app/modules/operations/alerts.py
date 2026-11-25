import logging
from time import sleep
from app.core.config import Settings
from app.infra.database import make_engine
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
from app.modules.operations.queue import QUEUES

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.operations.models import AlertDelivery, TaskOutbox, WorkerHeartbeat
from app.modules.approval.models import ApprovalTask
from app.modules.procurement.models import Project


logger = logging.getLogger(__name__)


def notify(engine, url):
    if not url:
        return
    target = urlsplit(url)
    if target.scheme != "https" or not target.hostname or target.username or target.password:
        logger.warning("Alert webhook must be an HTTPS URL")
        return
    now = datetime.now(timezone.utc)
    with Session(engine) as db:
        stale = [
            row.queue for row in db.scalars(select(WorkerHeartbeat).where(WorkerHeartbeat.seen_at <= now - timedelta(seconds=90)))
        ]
        live = set(db.scalars(select(WorkerHeartbeat.queue)))
        stale.extend(queue for queue in QUEUES if queue not in live)
        oldest = db.scalar(select(func.min(TaskOutbox.created_at)).where(TaskOutbox.dispatched_at.is_(None)))
        if oldest and oldest.tzinfo is None:
            oldest = oldest.replace(tzinfo=timezone.utc)
        messages = {f"worker:{queue}": f"{queue} Worker 心跳已超过 90 秒" for queue in stale}
        if oldest and oldest <= now - timedelta(minutes=5):
            messages["outbox"] = "最早的出站任务已等待超过 5 分钟"
        stuck = db.scalar(select(func.count()).select_from(ApprovalTask).join(Project).where(
            Project.trashed_at.is_(None), ApprovalTask.workflow_retry_at.is_not(None),
            ApprovalTask.created_at <= now - timedelta(minutes=15),
        ))
        if stuck:
            messages['approval'] = '有审批归档任务持续重试，请检查评估 Worker 和报告存储'
        for code, message in messages.items():
            row = db.get(AlertDelivery, code)
            seen = (row.sent_at if row.sent_at.tzinfo else row.sent_at.replace(tzinfo=timezone.utc)) if row else None
            if seen and now - seen < timedelta(minutes=15):
                continue
            try:
                with httpx.Client(timeout=5, follow_redirects=False) as client:
                    client.post(url, json={"text": "[补天采购] " + message}).raise_for_status()
                if row:
                    row.sent_at = now
                else:
                    db.add(AlertDelivery(code=code, sent_at=now))
                db.commit()
            except (httpx.HTTPError, ValueError) as exc:
                logger.warning("Alert delivery failed code=%s error_type=%s", code, type(exc).__name__)



def main():
    logging.basicConfig(level=logging.INFO)
    settings = Settings.from_environment()
    if not settings.alert_webhook:
        raise SystemExit("请配置 SMARTPROCURE_ALERT_WEBHOOK")
    engine = make_engine(settings.database_url)
    try:
        while True:
            try:
                notify(engine, settings.alert_webhook)
            except Exception as exc:
                logger.warning("Alert check failed error_type=%s", type(exc).__name__)
            sleep(30)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
