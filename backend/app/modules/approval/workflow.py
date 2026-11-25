import logging
from time import monotonic
from app.modules.operations.telemetry import load_trace, record
from datetime import datetime, timedelta, timezone
from typing import Literal, TypedDict
from uuid import UUID

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.modules.approval.checkpoints import approval_checkpointer
from app.modules.approval.models import ApprovalDecision, ApprovalTask
from app.modules.approval.service import OUTCOMES, archive_report
from app.modules.procurement.models import Project


logger = logging.getLogger(__name__)


class ApprovalState(TypedDict, total=False):
    task_id: str
    snapshot_hash: str
    outcome: Literal["APPROVE", "RETURN", "REJECT", "WITHDRAW"]


def thread_config(task_id):
    return {"configurable": {"thread_id": f"approval:{task_id}"}}


def build_approval_graph(engine, checkpointer):
    def wait_for_decision(state: ApprovalState):
        decision_id = interrupt({"task_id": state["task_id"], "snapshot_hash": state["snapshot_hash"]})
        if decision_id != state["task_id"]:
            raise ValueError("审批决定与运行线程不匹配")
        with Session(engine) as session:
            task = session.get(ApprovalTask, UUID(state["task_id"]))
            decision = session.get(ApprovalDecision, UUID(decision_id))
            if (task is None or decision is None or task.snapshot_hash != state["snapshot_hash"]
                    or task.status != OUTCOMES[decision.outcome]):
                raise ValueError("审批决定与冻结快照不匹配")
            expected_actor = task.submitted_by if decision.outcome == "WITHDRAW" else task.approver
            if decision.actor != expected_actor:
                raise ValueError("审批决定与冻结快照不匹配")
            return {"outcome": decision.outcome}

    builder = StateGraph(ApprovalState)
    builder.add_node("wait_for_decision", wait_for_decision)
    builder.add_edge(START, "wait_for_decision")
    builder.add_edge("wait_for_decision", END)
    return builder.compile(checkpointer=checkpointer)


def advance(engine, session, task, *, storage=None):
    config = thread_config(task.id)
    with approval_checkpointer(engine) as checkpointer:
        graph = build_approval_graph(engine, checkpointer)
        state = graph.get_state(config)
        if not state.values:
            graph.invoke({"task_id": str(task.id), "snapshot_hash": task.snapshot_hash}, config, durability="sync")
            state = graph.get_state(config)
        elif state.next and not state.interrupts:
            # Recover a checkpoint written before the graph reached its interrupt.
            graph.invoke(None, config, durability="sync")
            state = graph.get_state(config)
        if state.values.get("snapshot_hash") != task.snapshot_hash or state.values.get("task_id") != str(task.id):
            raise ValueError("审批检查点与数据库快照不匹配")
        if task.workflow_status == "QUEUED":
            if not state.interrupts:
                raise ValueError("审批图未到达人工审批节点")
            task.workflow_status = "WAITING"
            return

        decision = session.get(ApprovalDecision, task.id)
        if decision is None:
            raise ValueError("审批决定尚未入库")
        if state.interrupts:
            graph.invoke(Command(resume=str(decision.task_id)), config, durability="sync")
            state = graph.get_state(config)
        if state.next or state.interrupts or state.values.get("outcome") != decision.outcome:
            raise ValueError("审批图未完成恢复")
        if decision.outcome == "APPROVE":
            archive_report(session, task, decision, actor="workflow", storage=storage)
        task.workflow_status = "COMPLETED"


def process_approval(engine, *, storage=None) -> bool:
    now = datetime.now(timezone.utc)
    started = monotonic()
    due = ("QUEUED", "RESUMING")
    with Session(engine) as session:
        task = session.scalar(
            select(ApprovalTask).join(Project)
            .where(
                Project.trashed_at.is_(None), ApprovalTask.workflow_status.in_(due),
                or_(ApprovalTask.workflow_retry_at.is_(None), ApprovalTask.workflow_retry_at <= now),
            )
            .order_by(ApprovalTask.created_at, ApprovalTask.id).limit(1)
            .with_for_update(of=(Project, ApprovalTask), skip_locked=True)
        )
        if task is None:
            return False
        original_status = task.workflow_status
        if engine.dialect.name == "sqlite":
            locked = session.execute(
                update(ApprovalTask)
                .where(
                    ApprovalTask.id == task.id, ApprovalTask.workflow_status == original_status,
                    ApprovalTask.project_id.in_(select(Project.id).where(Project.trashed_at.is_(None))),
                    or_(ApprovalTask.workflow_retry_at.is_(None), ApprovalTask.workflow_retry_at <= now),
                )
                .values(workflow_status=original_status)
                .execution_options(synchronize_session=False)
            )
            if locked.rowcount != 1:
                return False
        task_id = task.id
        correlation = load_trace(session, "approval-start" if original_status == "QUEUED" else "approval-resume", task_id)
        try:
            # A failed graph step can roll back its business writes while the checkpoint stays replayable.
            with session.begin_nested():
                advance(engine, session, task, storage=storage)
                task.workflow_retry_at = None
        except Exception as exc:
            logger.warning("Approval workflow %s will retry (%s)", task_id, type(exc).__name__)
            task.workflow_retry_at = datetime.now(timezone.utc) + timedelta(seconds=15)
        outcome = "RETRY" if task.workflow_retry_at else task.workflow_status
        session.commit()
    record(engine, "graph.approval", started, outcome, task_id=task_id, correlation=correlation)
    return True
