from contextlib import contextmanager
import logging
from threading import Event, Thread
from datetime import datetime, timedelta, timezone
from time import monotonic, sleep

from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.modules.operations.models import IdempotentWrite, OperationSample, TaskOutbox, WorkerHeartbeat
from app.modules.operations.telemetry import trace_id


logger = logging.getLogger(__name__)
QUEUES = ("documents", "evaluation")
HEARTBEAT_INTERVAL = 10
QUEUE_LIMIT = 500


def enqueue(session, queue, kind, task_id):
    session.add(TaskOutbox(queue=queue, kind=kind, task_id=task_id, created_at=datetime.now(timezone.utc), trace_id=trace_id()))


class TaskQueue:
    def __init__(self, engine, queue, redis_url, namespace="smartprocure"):
        self.engine = engine
        self.name = queue
        self.key = f"{namespace}:jobs:{queue}"
        self.redis = Redis.from_url(
            redis_url, socket_timeout=3, socket_connect_timeout=1, retry=Retry(NoBackoff(), 0),
        ) if redis_url else None
        self.transport = "DATABASE"
        self.last_heartbeat = float("-inf")
        self.redis_retry_at = 0
        self.last_pruned = float('-inf')

    @contextmanager
    def run(self):
        stop = Event()

        def deliver():
            while not stop.is_set():
                try:
                    self.dispatch()
                    self.heartbeat()
                except Exception as exc:
                    logger.warning("task_queue=%s error_type=%s", self.name, type(exc).__name__)
                stop.wait(0.75 if self.redis else 2)

        thread = Thread(target=deliver, name=f"queue-{self.name}", daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join()
            if self.redis:
                self.redis.close()

    def dispatch(self):
        if self.redis is None:
            # Polling deployments consume the same notification intent without a broker.
            with Session(self.engine) as db:
                db.execute(update(TaskOutbox).where(TaskOutbox.queue == self.name, TaskOutbox.dispatched_at.is_(None))
                           .values(dispatched_at=datetime.now(timezone.utc)))
                db.commit()
            return
        if monotonic() < self.redis_retry_at:
            return
        try:
            with Session(self.engine) as db:
                rows = list(db.scalars(
                    select(TaskOutbox).where(TaskOutbox.queue == self.name, TaskOutbox.dispatched_at.is_(None))
                    .order_by(TaskOutbox.created_at, TaskOutbox.id).limit(50).with_for_update(skip_locked=True)
                ))
                if rows:
                    with self.redis.pipeline() as pipeline:
                        pipeline.rpush(self.key, *(f"{row.kind}:{row.task_id}" for row in rows))
                        pipeline.ltrim(self.key, -QUEUE_LIMIT, -1)
                        pipeline.expire(self.key, 3600)
                        pipeline.execute()
                    now = datetime.now(timezone.utc)
                    for row in rows:
                        row.dispatched_at = now
                    db.commit()
                elif self.transport != "REDIS":
                    self.redis.ping()
            self.transport = "REDIS"
        except RedisError as exc:
            self.unavailable(exc)

    def unavailable(self, error):
        if self.transport != "FALLBACK":
            logger.warning("task_queue=%s transport=fallback error_type=%s", self.name, type(error).__name__)
        self.transport = "FALLBACK"
        self.redis_retry_at = monotonic() + 5

    def wait(self):
        if self.transport == "REDIS":
            try:
                self.redis.blpop(self.key, timeout=2)
                return
            except RedisError as exc:
                self.unavailable(exc)
        sleep(2)

    def heartbeat(self):
        now_tick = monotonic()
        if now_tick - self.last_heartbeat < HEARTBEAT_INTERVAL:
            return
        now = datetime.now(timezone.utc)
        values = {"seen_at": now, "transport": self.transport}
        insert = pg_insert if self.engine.dialect.name == "postgresql" else sqlite_insert
        with Session(self.engine) as db:
            db.execute(insert(WorkerHeartbeat).values(queue=self.name, **values)
                       .on_conflict_do_update(index_elements=[WorkerHeartbeat.queue], set_=values))
            db.execute(TaskOutbox.__table__.delete().where(
                TaskOutbox.queue == self.name, TaskOutbox.dispatched_at < now - timedelta(days=7),
            ))
            if self.name == 'evaluation' and now_tick - self.last_pruned > 3600:
                db.execute(OperationSample.__table__.delete().where(OperationSample.created_at < now - timedelta(days=7)))
                db.execute(IdempotentWrite.__table__.delete().where(IdempotentWrite.created_at < now - timedelta(days=7)))
                self.last_pruned = now_tick
            db.commit()
        self.last_heartbeat = now_tick
