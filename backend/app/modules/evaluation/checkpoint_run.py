from contextlib import contextmanager

from filelock import FileLock, Timeout
from sqlalchemy import text

from app.modules.approval.checkpoints import approval_checkpointer
from app.modules.evaluation.graph import build_graph


@contextmanager
def evaluation_lock(engine):
    if engine.dialect.name == "postgresql":
        with engine.connect() as connection:
            # One evaluation orchestrator per database; nodes still fan out concurrently.
            acquired = connection.execute(text("SELECT pg_try_advisory_lock(41504943002)")).scalar_one()
            try:
                yield acquired
            finally:
                if acquired:
                    connection.execute(text("SELECT pg_advisory_unlock(41504943002)"))
    else:
        lock = FileLock(engine.url.database + ".evaluation.lock", timeout=0)
        try:
            lock.acquire()
        except Timeout:
            yield False
        else:
            try:
                yield True
            finally:
                lock.release()


def resume_evaluation(engine, matcher, run_id, snapshot):
    config = {"configurable": {"thread_id": f"evaluation:{run_id}"}, "max_concurrency": 4}
    with approval_checkpointer(engine) as saver:
        graph = build_graph(matcher, checkpointer=saver)
        state = graph.get_state(config)
        if not state.values:
            return graph.invoke({"snapshot": snapshot}, config, durability="sync")["result"]
        if state.values.get("snapshot") != snapshot:
            raise ValueError("评估快照和检查点不一致")
        if state.next:
            return graph.invoke(None, config, durability="sync")["result"]
        return state.values["result"]
