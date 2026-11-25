from datetime import datetime, timedelta, timezone
import os
from uuid import UUID

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.infra.object_store import OSS_PREFIX
from app.main import create_app
from app.modules.approval.checkpoints import approval_checkpointer
from app.modules.documents.models import Attachment, ParseJob
from app.modules.documents.parsers import PDF
from app.modules.evaluation.matcher import EvidenceMatcher
from app.modules.evaluation.worker import process_resumable
from app.modules.procurement.gap_tasks import PREFIX as GAP_PREFIX
from app.modules.procurement.models import Project, ProjectPurge, Quotation, QuotationVersion, RequirementImport
from app.modules.procurement.project_purge import RETENTION, run_maintenance
from app.modules.procurement.requirement_imports import PREFIX as REQUIREMENT_PREFIX
from app.modules.procurement.workflow_models import GapTask


@pytest.fixture(params=["sqlite", "postgresql"])
def instance(tmp_path, monkeypatch, request):
    if request.param == "sqlite":
        url = f"sqlite:///{(tmp_path / 'purge.sqlite3').as_posix()}"
    else:
        url = os.getenv("SMARTPROCURE_PURGE_TEST_DATABASE_URL")
        if not url:
            pytest.skip("需要独立的 PostgreSQL 测试库")
    monkeypatch.setenv("DATABASE_URL", url)
    command.upgrade(Config("alembic.ini"), "head")
    app = create_app(Settings(url, "buyer", "requester"))
    with approval_checkpointer(app.state.engine, setup=True):
        pass
    return app


def test_manual_and_scheduled_project_purge(instance, monkeypatch):
    now = datetime.now(timezone.utc)
    engine = instance.state.engine
    buyer = {"Authorization": "Bearer buyer"}
    requester = {"Authorization": "Bearer requester"}
    removed = []
    blocked = {f"{OSS_PREFIX}owned.pdf"}

    def remove(key, *, backend, prefix):
        if prefix + key in blocked:
            raise PermissionError("simulated OSS permission failure")
        removed.append((backend, prefix, key))

    monkeypatch.setattr(instance.state.storage, "remove", remove)
    with TestClient(instance, headers=buyer) as client:
        def create(name, headers=None):
            response = client.post("/api/v1/projects", json={"name": name, "category": "办公设备"}, headers=headers)
            return UUID(response.raise_for_status().json()["id"])

        def act(project, action, **kwargs):
            return client.post(f"/api/v1/projects/{project}/{action}", **kwargs)

        def trash():
            return {UUID(row["id"]): row for row in client.get("/api/v1/projects/trash").raise_for_status().json()}

        retry_create = {**buyer, "Idempotency-Key": "create-purge-candidate"}
        manual = create("手动删除", retry_create)
        scheduled = create("到期删除")
        in_time = create("保留至期限")
        active = create("保留共享对象")
        with Session(engine) as db:
            first = db.get(Project, manual)
            project_key = f"{first.organization_id}/{manual}/requirement.pdf"
            requirement_import = RequirementImport(project_id=manual, filename="requirement.pdf", sha256="1" * 64,
                object_key=project_key, created_at=now, created_by="buyer-demo", status="READY",
                next_run_at=now, deadline=now)
            gap = GapTask(project_id=manual, gap_key="gap", gap={}, assignee="buyer-demo", due_on=now.date(),
                          status="OPEN", version=1, history=[{"document": {"sha256": "2" * 64}}])
            db.add_all([requirement_import, gap])
            db.flush()
            gap_key = f"{first.organization_id}/{gap.id}/{'2' * 64}.pdf"
            for project, identifier, key in ((manual, 1, "owned.pdf"), (manual, 2, "shared.pdf"), (active, 3, "shared.pdf")):
                quote = Quotation(project_id=project, supplier_name=f"test-{identifier}", versions=[
                    QuotationVersion(version=1, amount=1, delivery_days=1, tax_included=True, created_by="buyer-demo")
                ])
                db.add(quote)
                db.flush()
                attachment = Attachment(quotation_version_id=quote.versions[0].id, name=key, media_type=PDF,
                                        size=10, sha256=str(identifier) * 64, storage_backend="oss", object_key=key)
                db.add(attachment)
                db.flush()
                db.add(ParseJob(attachment_id=attachment.id, status="READY", next_run_at=now, deadline=now))
            db.commit()

        requirement = act(manual, "requirement-versions", json={
            "due_date": "2027-01-31", "items": [{"title": "设备", "specification": "显示器", "quantity": 1, "unit": "台"}],
        }).raise_for_status().json()
        client.post(f"/api/v1/requirement-versions/{requirement['id']}/publish").raise_for_status()
        evaluation = act(manual, "evaluation-runs", json={}).raise_for_status().json()
        assert process_resumable(engine, EvidenceMatcher())
        check = {"configurable": {"thread_id": f"evaluation:{evaluation['id']}"}}
        with approval_checkpointer(engine) as saver:
            assert saver.get(check) is not None
        assert act(manual, "purge", json={"trashed_at": now.isoformat()}).status_code == 409
        for project in (manual, scheduled, in_time):
            assert act(project, "trash").status_code == 204
        with Session(engine) as db:
            db.execute(update(Project).where(Project.id == scheduled).values(trashed_at=now - RETENTION))
            db.execute(update(Project).where(Project.id == in_time).values(trashed_at=now - RETENTION + timedelta(seconds=1)))
            db.commit()
        projects = trash()
        assert datetime.fromisoformat(projects[scheduled]["purge_at"]) == now
        assert datetime.fromisoformat(projects[manual]["purge_at"]) - datetime.fromisoformat(projects[manual]["trashed_at"]) == RETENTION
        body = {"trashed_at": projects[manual]["trashed_at"]}
        assert act(manual, "purge", headers=requester, json=body).status_code == 404
        assert act(manual, "purge", json={"trashed_at": (now - RETENTION).isoformat()}).status_code == 409
        requested = act(manual, "purge", json=body)
        assert requested.status_code == 202 and requested.json()["purge_requested_at"]
        assert act(manual, "purge", json=body).json() == requested.json()
        assert act(manual, "restore").status_code == 409

        run_maintenance(engine, instance.state.storage, now=now)
        assert set(trash()) == {manual, in_time}
        timestamp = datetime.fromisoformat(requested.json()["purge_requested_at"]) + timedelta(seconds=1)
        run_maintenance(engine, instance.state.storage, now=timestamp)
        assert trash()[manual]["purge_retry_at"]
        assert act(manual, "restore").status_code == 409
        with Session(engine) as db:
            assert db.get(ProjectPurge, manual).attempts == 1
            assert not db.scalar(select(Quotation.id).where(Quotation.project_id == manual))
        blocked.clear()
        run_maintenance(engine, instance.state.storage, now=timestamp + timedelta(minutes=2))
        assert manual not in trash()
        assert {key for _, prefix, key in removed if prefix == OSS_PREFIX} == {"owned.pdf", "owned.pdf.mineru.zip"}
        assert ("oss", GAP_PREFIX, gap_key) in removed
        assert {key for _, prefix, key in removed if prefix == REQUIREMENT_PREFIX} == {project_key, project_key + ".mineru.zip"}
        with approval_checkpointer(engine) as saver:
            assert saver.get(check) is None
        events = client.get("/api/v1/organization/audit-events", params={"action": "PROJECT_PURGED"}).raise_for_status().json()
        assert {row["resource_id"]: row["detail"]["source"] for row in events}[str(manual)] == "MANUAL"
        assert {row["resource_id"]: row["detail"]["source"] for row in events}[str(scheduled)] == "SCHEDULED"
        assert create("手动删除", retry_create) != manual
