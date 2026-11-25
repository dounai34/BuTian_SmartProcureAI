import logging
from contextvars import ContextVar
from datetime import datetime, timezone
from time import monotonic
from uuid import uuid4

from sqlalchemy.orm import Session

from app.modules.operations.models import OperationSample


logger = logging.getLogger(__name__)
trace = ContextVar("request_trace", default=None)
task = ContextVar("operation_task", default=None)
engine_context = ContextVar("operation_engine", default=None)


def trace_id():
    return trace.get() or uuid4().hex


def record(engine, stage, started, outcome, *, task_id=None, correlation=None, tokens=None):
    try:
        with Session(engine) as db:
            db.add(OperationSample(stage=stage, outcome=outcome,
                                   duration_ms=max(0, int((monotonic() - started) * 1000)),
                                   task_id=task_id, trace_id=correlation, tokens=tokens,
                                   created_at=datetime.now(timezone.utc)))
            db.commit()
    except Exception as exc:
        logger.warning("operation_sample stage=%s error_type=%s", stage, type(exc).__name__)


def load_trace(db, kind, task_id):
    from sqlalchemy import select
    from app.modules.operations.models import TaskOutbox
    return db.scalar(select(TaskOutbox.trace_id).where(
        TaskOutbox.kind == kind, TaskOutbox.task_id == task_id,
    ).order_by(TaskOutbox.created_at.desc(), TaskOutbox.id.desc()).limit(1))


def model_call(stage, callback):
    started = monotonic()
    outcome = "FAILED"
    tokens = None
    try:
        result = callback()
        raw = result.get("raw") if isinstance(result, dict) else None
        usage = getattr(raw, "usage_metadata", None) or {}
        tokens = usage.get("total_tokens")
        outcome = ("FAILED" if isinstance(result, dict) and result.get("parsing_error") else "COMPLETED")
        return result
    finally:
        engine = engine_context.get()
        if engine is not None:
            record(engine, stage, started, outcome, task_id=task.get(), correlation=trace.get(), tokens=tokens)
