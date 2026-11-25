import logging
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from time import monotonic, sleep
from uuid import uuid4

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.infra.database import make_engine
from app.infra.object_store import make_storage
from app.modules.approval.checkpoints import approval_checkpointer
from app.modules.approval.workflow import process_approval
from app.modules.compliance.models import RiskRun
from app.modules.compliance.retrieval import calculate_review
from app.modules.documents.materials import lock_project
from app.modules.evaluation.checkpoint_run import evaluation_lock, resume_evaluation
from app.modules.evaluation.matcher import EvidenceMatcher
from app.modules.evaluation.models import EvaluationRun
from app.modules.operations.queue import TaskQueue
from app.modules.operations.telemetry import engine_context, load_trace, record, task, trace
from app.modules.procurement.models import Project
from app.modules.procurement.project_workflow import process_project_workflow


logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 3


def claim_next(engine, model):
    now = datetime.now(timezone.utc)
    claimable = or_(
        model.status == "QUEUED",
        and_(model.status == "RUNNING", model.lease_until <= now),
    )
    with Session(engine) as session:
        run = session.scalar(select(model).join(Project).where(claimable, Project.trashed_at.is_(None))
                             .order_by(model.created_at).limit(1))
        if run is None:
            return None
        if not lock_project(session, run.project_id):
            return None
        token = uuid4()
        values = {
            "status": "RUNNING", "lease_token": token, "lease_until": now + timedelta(minutes=12),
            "attempts": model.attempts + 1,
        }
        if run.attempts >= MAX_ATTEMPTS:
            values = {
                "status": "FAILED", "lease_token": None, "lease_until": None,
                "error": "任务多次中断，请重新发起",
            }
        count = session.execute(
            update(model)
            .where(model.id == run.id, claimable, model.attempts == run.attempts)
            .values(**values)
            .execution_options(synchronize_session=False)
        ).rowcount
        run_id, snapshot = run.id, run.snapshot
        session.commit()
        if count == 1 and values["status"] == "RUNNING":
            return run_id, token, snapshot
        return None


def process_run(engine, model, compute, *, resumable=False) -> bool:
    claim = claim_next(engine, model)
    if claim is None:
        return False
    run_id, token, snapshot = claim
    started = monotonic()
    kind = "evaluate" if model is EvaluationRun else "risk"
    with Session(engine) as session:
        correlation = load_trace(session, kind, run_id)
    trace_token = trace.set(correlation)
    task_token = task.set(run_id)
    engine_token = engine_context.set(engine)
    try:
        changes = {"status": "COMPLETED", "result": compute(snapshot), "error": None}
    except Exception as exc:
        logger.error("%s %s failed (%s)", model.__name__, run_id, type(exc).__name__)
        changes = ({"status": "RUNNING", "error": "评估步骤暂时失败，等待从检查点重试"} if resumable
                   else {"status": "FAILED", "error": "计算失败，请重新发起"})
    finally:
        engine_context.reset(engine_token)
        task.reset(task_token)
        trace.reset(trace_token)
    retry_at = datetime.now(timezone.utc) + timedelta(seconds=15) if changes['status'] == 'RUNNING' else None
    with Session(engine) as session:
        session.execute(
            update(model)
            .where(model.id == run_id, model.status == "RUNNING", model.lease_token == token)
            .values(lease_token=None, lease_until=retry_at, **changes)
        )
        session.commit()
    record(engine, kind, started, changes["status"], task_id=run_id, correlation=correlation)
    logger.info("job=%s task_id=%s status=%s duration_ms=%d", model.__tablename__, run_id, changes["status"],
                (monotonic() - started) * 1000)
    return True


def process_one(engine, graph) -> bool:
    def compute(snapshot):
        return graph.invoke({"snapshot": snapshot}, config={"max_concurrency": 4})["result"]

    return process_run(engine, EvaluationRun, compute)


def process_resumable(engine, matcher):
    with evaluation_lock(engine) as acquired:
        if not acquired:
            return False
        return process_run(engine, EvaluationRun, lambda snapshot: resume_evaluation(engine, matcher, task.get(), snapshot),
                           resumable=True)


def main():
    logging.basicConfig(level=logging.INFO)
    settings = Settings.from_environment()
    engine = make_engine(settings.database_url)
    if engine.dialect.name == "sqlite" and not (settings.buyer_key or settings.requester_key):
        settings = replace(settings, buyer_key="local-buyer-demo")
    queue = TaskQueue(engine, "evaluation", settings.redis_url, settings.queue_namespace)
    matcher = EvidenceMatcher()
    report_storage = make_storage() if settings.report_oss else None
    logger.info("Supplier evaluation and approval worker started")
    initialized = False
    with queue.run():
        while True:
            try:
                if not initialized:
                    with approval_checkpointer(engine, setup=True):
                        pass
                    initialized = True
                advanced = process_approval(engine, storage=report_storage)
                evaluated = process_resumable(engine, matcher)
                reviewed = process_run(engine, RiskRun, lambda snapshot: calculate_review(engine, snapshot))
                coordinated = process_project_workflow(engine, settings)
                if not advanced and not evaluated and not reviewed and not coordinated:
                    queue.wait()
            except Exception as exc:
                logger.warning("Evaluation queue temporarily unavailable (%s)", type(exc).__name__)
                sleep(5)


if __name__ == "__main__":
    main()
