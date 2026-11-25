from datetime import datetime, timezone
import os
from uuid import uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.main import create_app
from app.modules.evaluation.graph import build_graph
from app.modules.evaluation.matcher import EvidenceMatcher
from app.modules.evaluation.worker import process_one
from app.modules.operations.models import TaskOutbox
from app.modules.operations.queue import TaskQueue


def test_outbox_failure_falls_back_to_durable_queue_and_metrics(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'operations.sqlite3').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    command.upgrade(Config("alembic.ini"), "head")
    settings = Settings(url, "test-buyer", "", admin_key="test-admin", redis_url="redis://127.0.0.1:1")
    app = create_app(settings)
    buyer = {"Authorization": "Bearer test-buyer"}
    admin = {"Authorization": "Bearer test-admin"}
    with TestClient(app) as client:
        project = client.post("/api/v1/projects", headers=buyer, json={"name": "任务测试", "category": "设备"}).json()
        base = f"/api/v1/projects/{project['id']}"
        created = client.post(f"{base}/requirement-versions", headers=buyer, json={
            "due_date": "2027-01-31",
            "items": [{"title": "预算", "specification": "1000元", "quantity": 1, "unit": "件"}],
        }).json()
        assert client.post(f"/api/v1/requirement-versions/{created['id']}/publish", headers=buyer).status_code == 200
        assert client.post(f"{base}/quotations", headers=buyer, json={
            "supplier_name": "测试供应商", "version": {"amount": "500.00", "tax_included": True, "delivery_days": 1},
        }).status_code == 201
        created = client.post(f"{base}/evaluation-runs", headers=buyer, json={})
        assert created.status_code == 202
        assert created.headers["X-Request-ID"]
        assert client.get("/api/v1/operations", headers=buyer).status_code == 403
        queue = TaskQueue(app.state.engine, "evaluation", settings.redis_url, "test")
        try:
            queue.dispatch()
            queue.heartbeat()
            assert queue.transport == "FALLBACK"
            metrics = client.get("/api/v1/operations", headers=admin).json()
            assert metrics["workers"][1]["pending_outbox"] == 1
            assert metrics["workers"][1]["transport"] == "FALLBACK"
            assert metrics["tasks"]["evaluation"]["QUEUED"] == 1
            assert process_one(app.state.engine, build_graph(EvidenceMatcher()))
            assert not process_one(app.state.engine, build_graph(EvidenceMatcher()))
            run = client.get(f"/api/v1/evaluation-runs/{created.json()['id']}", headers=buyer).json()
            assert run["status"] == "COMPLETED"
            trace = client.get('/api/v1/operations/history', headers=admin, params={'correlation': created.headers['X-Request-ID']}).json()
            assert {'evaluate', 'graph.score'}.issubset({sample['stage'] for sample in trace})
            with Session(app.state.engine) as db:
                row = db.scalar(select(TaskOutbox))
                assert str(row.task_id) == run["id"] and row.dispatched_at is None
        finally:
            queue.redis.close()


def test_live_redis_receives_notification_without_duplicate_dispatch(tmp_path, monkeypatch):
    redis_url = os.getenv("SMARTPROCURE_TEST_REDIS_URL")
    if not redis_url:
        pytest.skip("未配置 Redis 测试地址")
    url = f"sqlite:///{(tmp_path / 'redis.sqlite3').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    command.upgrade(Config("alembic.ini"), "head")
    app = create_app(Settings(url, "", ""))
    queue = TaskQueue(app.state.engine, "documents", redis_url, "smartprocure-test-" + uuid4().hex)
    job_id = uuid4()
    try:
        with Session(app.state.engine) as db:
            db.add(TaskOutbox(queue="documents", kind="parse", task_id=job_id, created_at=datetime.now(timezone.utc)))
            db.commit()
        queue.dispatch()
        queue.dispatch()
        message = queue.redis.blpop(queue.key, timeout=1)
        assert message and message[1].decode() == f"parse:{job_id}"
        assert queue.redis.llen(queue.key) == 0
        with Session(app.state.engine) as db:
            assert db.scalar(select(TaskOutbox)).dispatched_at is not None
    finally:
        queue.redis.close()
        app.state.engine.dispose()



def test_alerts_notify_once_without_forwarding_business_content(tmp_path, monkeypatch):
    from app.modules.operations import alerts

    url = f"sqlite:///{(tmp_path / 'alerts.sqlite3').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    command.upgrade(Config("alembic.ini"), "head")
    app = create_app(Settings(url, "", ""))
    received = []

    class Webhook:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def post(self, url, *, json):
            assert url == "https://alerts.example.invalid/hook"
            received.append(json["text"])
            return self

        def raise_for_status(self):
            pass

    monkeypatch.setattr(alerts.httpx, "Client", Webhook)
    try:
        for _ in range(2):
            alerts.notify(app.state.engine, "https://alerts.example.invalid/hook")
        assert len(received) == 2
        assert all("Worker" in message for message in received)
    finally:
        app.state.engine.dispose()
