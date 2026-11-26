import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
from threading import Barrier
from uuid import UUID

import pytest

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from openpyxl import Workbook
from psycopg import connect
from sqlalchemy import update
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.infra import object_store
from app.main import create_app
from app.modules.approval.checkpoints import approval_checkpointer
from app.modules.approval.models import ApprovalTask
from app.modules.approval.workflow import build_approval_graph, process_approval, thread_config
from app.modules.compliance.models import RiskRun
from app.modules.compliance.retrieval import calculate_review
from app.modules.documents.worker import process_one as parse_one
from app.modules.evaluation.graph import build_graph
from app.modules.evaluation.matcher import EvidenceMatcher
from app.modules.evaluation.worker import process_one, process_run


@pytest.mark.parametrize("database", ["sqlite", "postgresql"])
def test_approval_report_audit_survive_restart_and_reject_stale_decisions(tmp_path, monkeypatch, database):
    if database == "postgresql":
        url = os.getenv("SMARTPROCURE_APPROVAL_TEST_DATABASE_URL")
        if not url:
            pytest.skip("需要独立且为空的 PostgreSQL 测试库")
        parsed = make_url(url)
        assert parsed.get_backend_name() == "postgresql"
        with connect(parsed.set(drivername="postgresql").render_as_string(hide_password=False)) as connection:
            existing = connection.execute("SELECT to_regclass('procurement_project')").fetchone()[0]
        assert existing is None, "请使用空测试库，避免修改已有项目"
    else:
        url = f"sqlite:///{(tmp_path / 'approvals.sqlite3').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    command.upgrade(Config("alembic.ini"), "head")
    settings = Settings(url, "test-buyer", "test-requester", "test-approver", admin_key="test-admin", report_oss=True)
    buyer = {"Authorization": "Bearer test-buyer"}
    requester = {"Authorization": "Bearer test-requester"}
    approver = {"Authorization": "Bearer test-approver"}
    app = create_app(settings)
    with approval_checkpointer(app.state.engine, setup=True):
        pass
    objects = {}
    monkeypatch.setattr(object_store.ObjectStorage, "put",
                        lambda self, key, content, media_type, *, prefix=object_store.OSS_PREFIX: objects.update({(prefix, key): content}))
    monkeypatch.setattr(object_store.ObjectStorage, "get",
                        lambda self, key, *, backend=object_store.OSS_BACKEND, prefix=object_store.OSS_PREFIX: objects[(prefix, key)])

    with TestClient(app, headers=buyer) as client:
        def post(path, data=None, status=201, **kwargs):
            response = client.post(path, json=data, **kwargs)
            assert response.status_code == status, response.text
            return response.json()

        project = post("/api/v1/projects", {"name": "演示采购 <script>测试</script>", "category": "设备"})
        base = f"/api/v1/projects/{project['id']}"
        tasks = f"{base}/approval-tasks"
        admin = {"Authorization": "Bearer test-admin"}
        assigned = post("/api/v1/accounts", {"name": "contract-approver", "display_name": "合同审批人", "role": "approver"}, headers=admin)
        independent = {"Authorization": "Bearer " + assigned["access_key"]}
        assert client.post(f"{base}/members/contract-approver").status_code == 204
        audits = f"{base}/audit-events"
        requirement = post(f"{base}/requirement-versions", {
            "due_date": "2027-01-31",
            "items": [{"title": "设备", "specification": "预算 1,200 元以内", "quantity": 1, "unit": "台"}],
        })
        post(f"/api/v1/requirement-versions/{requirement['id']}/publish", status=200)
        quote = post(f"{base}/quotations", {
            "supplier_name": "甲供应商", "version": {"amount": "1000", "tax_included": True, "delivery_days": 10},
        })
        quotation_id = quote["versions"][0]["id"]
        workbook = Workbook()
        workbook.active.title = "合同明细"
        workbook.active.append(["报价总额", 1000])
        workbook.active.append(["交期（天）", 10])
        workbook.active.append(["税口径", "含税"])
        file = BytesIO()
        workbook.save(file)
        workbook.close()
        upload = client.post(f"/api/v1/quotation-versions/{quotation_id}/attachments", files={
            "file": ("contract.xlsx", file.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
        })
        assert upload.status_code == 202, upload.text
        engine = app.state.engine
        assert parse_one(engine, app.state.storage, None)
        attachment = client.get(f"/api/v1/quotation-versions/{quotation_id}/attachments").json()[0]
        assert attachment["evidence"], attachment
        evidence_id = attachment["evidence"][0]["id"]

        graph = build_graph(EvidenceMatcher())
        evaluation = post(f"{base}/evaluation-runs", {}, status=202)
        assert process_one(engine, graph)
        reviewed = post(f"/api/v1/evaluation-runs/{evaluation['id']}/reviews", {"findings": [{
            "quotation_version_id": quotation_id, "requirement_item_id": requirement["items"][0]["id"],
            "verdict": "PASS", "note": "报价 1,000 元，符合预算", "evidence_ids": [evidence_id],
        }]}, status=202)
        assert process_one(engine, graph)
        policy = post(f"{base}/policy-versions", {
            "code": "PAY", "title": "付款规则", "source": "采购制度第 7 页",
            "effective_from": "2026-01-01",
            "clauses": [{"number": "第 1 条", "title": "合同金额", "text": "合同金额不得超过预算 1,200 元。"}],
        })
        post(f"/api/v1/policy-versions/{policy['id']}/publish", status=200)
        risk = post(f"{base}/risk-review-runs", {
            "evaluation_run_id": reviewed["id"], "as_of": "2026-11-21", "attachment_ids": [attachment["id"]],
        }, status=202)
        assert process_run(engine, RiskRun, lambda snapshot: calculate_review(engine, snapshot))
        submit = {
            "evaluation_run_id": reviewed["id"], "risk_run_id": risk["id"], "quotation_version_id": quotation_id,
            "reason": "报价与条文已经复核",
        }
        assert client.get(base, headers=approver).status_code == 404
        assert client.post(tasks, json=submit).status_code == 409
        risk_url = f"/api/v1/risk-review-runs/{risk['id']}/decisions"
        verify = {
            "quotation_version_id": quotation_id, "clause_id": policy["clauses"][0]["id"],
            "verdict": "NO_ISSUE", "evidence_ids": [evidence_id], "note": "合同金额为 1,000 元",
        }
        post(risk_url, verify)
        first = post(tasks, submit)
        first_path = f"/api/v1/approval-tasks/{first['id']}"
        assert first["status"] == "PENDING" and first["workflow_status"] == "QUEUED"
        assert client.post(tasks, json=submit).status_code == 409
        assert client.post(f"{first_path}/report").status_code == 409
        assert client.get(first_path, headers=requester).status_code == 403
        assert client.get(base, headers=approver).status_code == 200
        assert client.post(f"{base}/requirement-versions", json={
            "due_date": "2027-01-31",
            "items": [{"title": "设备", "specification": "预算 1,200 元以内", "quantity": 1, "unit": "台"}],
        }, headers=approver).status_code == 403
        attempted = {"version": 1, "snapshot_hash": first["snapshot_hash"], "outcome": "APPROVE", "reason": "同意"}
        assert client.post(f"{first_path}/decisions", json=attempted).status_code == 403
        assert client.post(f"{first_path}/decisions", json=attempted, headers=approver).status_code == 409
        assert process_approval(engine)
        assert client.get(first_path).json()["workflow_status"] == "WAITING"
        assert client.post(f"{first_path}/decisions", json={**attempted, "snapshot_hash": "0" * 64},
                           headers=approver).status_code == 409
        post(risk_url, {**verify, "note": "补充复核：确认合同金额为含税 1,000 元"})
        assert client.post(f"{first_path}/decisions", json=attempted, headers=approver).status_code == 409
        returned = post(f"{first_path}/decisions", {**attempted, "outcome": "RETURN"},
                        status=200, headers=approver)
        assert returned["status"] == "RETURNED" and returned["report"] is None
        assert process_approval(engine)
        assert client.get(first_path).json()["workflow_status"] == "COMPLETED"
        queued = post(tasks, submit)
        queued_path = f"/api/v1/approval-tasks/{queued['id']}"
        payload = {"version": queued["version"], "snapshot_hash": queued["snapshot_hash"], "reason": "补充材料"}
        assert client.post(queued_path + "/withdraw", json=payload, headers=approver).status_code == 403
        assert client.post(queued_path + "/withdraw", json={**payload, "snapshot_hash": "0" * 64}).status_code == 409
        replay = {**buyer, "Idempotency-Key": "withdraw-before-checkpoint"}
        withdrawn = post(queued_path + "/withdraw", payload, status=200, headers=replay)
        assert withdrawn["status"] == "WITHDRAWN" and withdrawn["decision"]["actor"] == "buyer-demo"
        assert post(queued_path + "/withdraw", payload, status=200, headers=replay) == withdrawn
        assert client.post(queued_path + "/withdraw", json=payload).status_code == 409
        assert process_approval(engine)
        assert client.get(queued_path).json()["workflow_status"] == "COMPLETED"
        second = post(tasks, submit)
        assert process_approval(engine)
        assert second["snapshot_hash"] != first["snapshot_hash"]

    restarted = create_app(settings)
    with TestClient(restarted, headers=buyer) as client:
        task_path = f"/api/v1/approval-tasks/{second['id']}"
        state = client.get(task_path, headers=approver).json()
        assert state["status"] == "PENDING" and state["workflow_status"] == "WAITING"
        with approval_checkpointer(restarted.state.engine) as saver:
            graph = build_approval_graph(restarted.state.engine, saver)
            paused = graph.get_state(thread_config(second["id"]))
            assert paused.interrupts[0].value["snapshot_hash"] == second["snapshot_hash"]
        approve = {**attempted, "snapshot_hash": second["snapshot_hash"]}
        barrier = Barrier(2, timeout=5)

        def decide():
            barrier.wait()
            return client.post(f"{task_path}/decisions", json=approve, headers=approver).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(decide) for _ in range(2)]
            assert sorted(future.result(timeout=10) for future in futures) == [200, 409]
        assert client.get(task_path).json()["workflow_status"] == "RESUMING"
        assert client.post(f"{task_path}/report").status_code == 409
        with monkeypatch.context() as failure:
            def fail_archive(*args, **kwargs):
                raise RuntimeError("simulated archive failure after graph completion")
            failure.setattr(object_store.ObjectStorage, "put", fail_archive)
            assert process_approval(restarted.state.engine, storage=restarted.state.storage)
        retrying = client.get(task_path).json()
        assert retrying["workflow_status"] == "RESUMING" and retrying["workflow_retry_at"]
        assert retrying["report"] is None
        with approval_checkpointer(restarted.state.engine) as saver:
            finished = build_approval_graph(restarted.state.engine, saver).get_state(thread_config(second["id"]))
            assert not finished.interrupts and finished.values["outcome"] == "APPROVE"
        with Session(restarted.state.engine) as session:
            session.execute(update(ApprovalTask).where(ApprovalTask.id == UUID(second["id"]))
                            .values(workflow_retry_at=datetime.now(timezone.utc) - timedelta(seconds=1)))
            session.commit()
        assert process_approval(restarted.state.engine, storage=restarted.state.storage)
        assert not process_approval(restarted.state.engine)
        assert client.get(task_path).json()["workflow_status"] == "COMPLETED"
        report = client.post(f"{task_path}/report")
        assert report.status_code == 200, report.text
        data = report.json()
        assert data['storage'] == 'OSS'
        assert len([key for key in objects if key[0] == 'smartprocure/reports/']) == 1
        assert client.post(f"{task_path}/report").json()["id"] == data["id"]
        report_path = f"/api/v1/reports/{data['id']}"
        downloaded = client.get(f"{report_path}/download")
        assert downloaded.status_code == 200
        assert sha256(downloaded.content).hexdigest() == data["content_hash"]
        assert "&lt;script&gt;测试&lt;/script&gt;" in downloaded.text
        assert "合同明细!B1" in downloaded.text and "采购制度第 7 页" in downloaded.text
        assert second["snapshot_hash"] in downloaded.text
        assert client.get(f"{report_path}/download", headers=requester).status_code == 403
        report_object = next(key for key in objects if key[0] == 'smartprocure/reports/')
        objects[report_object] = b'changed'
        assert client.get(f"{report_path}/download").status_code == 503
        objects[report_object] = downloaded.content
        events = client.get(audits, params={"task_id": second["id"]}).json()
        assert [row["action"] for row in events] == ["REPORT_ARCHIVED", "APPROVAL_DECIDED", "APPROVAL_SUBMITTED"]
        assert events[0]["detail"]["content_hash"] == data["content_hash"]
        assert events[1]["actor"] == "approver-demo"
        assert client.get(audits, headers=approver).status_code == 200
        assert client.get(audits, headers=requester).status_code == 403

        access = client.post(f"{base}/access", json={"approver": "contract-approver"})
        assert access.status_code == 200
        third_response = client.post(tasks, json={**submit, "reason": "验证新报价发布后的处理"})
        assert third_response.status_code == 201
        third = third_response.json()
        assert third["approver"] == "contract-approver"
        assert client.post("/api/v1/accounts/contract-approver/status", json={"enabled": False}, headers=admin).status_code == 409
        assert process_approval(restarted.state.engine)
        third_path = f"/api/v1/approval-tasks/{third['id']}"
        revision = client.post(f"/api/v1/quotations/{quote['id']}/versions", json={
            "amount": "1050", "tax_included": True, "delivery_days": 12,
        })
        assert revision.status_code == 201
        third_decision = {**approve, "snapshot_hash": third["snapshot_hash"]}
        assert client.post(f"{third_path}/decisions", json=third_decision, headers=approver).status_code == 403
        assert client.post(f"{third_path}/decisions", json=third_decision, headers=independent).status_code == 409
        rejected = client.post(f"{third_path}/decisions", json={**third_decision, "outcome": "REJECT"}, headers=independent)
        assert rejected.status_code == 200 and rejected.json()["status"] == "REJECTED"
        assert process_approval(restarted.state.engine)
        rejected_task = client.get(third_path).json()
        assert rejected_task["workflow_status"] == "COMPLETED" and rejected_task["report"] is None
        assert client.post(f"{third_path}/report").status_code == 409
        assert client.get(f"{report_path}/download").content == downloaded.content
        original = f"/api/v1/attachments/{attachment['id']}/original"
        assert client.get(original, headers=buyer).content == file.getvalue()
        archived = f"{task_path}/evidence/{evidence_id}/preview"
        params = {"attachment_id": attachment["id"]}
        assert client.post(f"/api/v1/attachments/{attachment['id']}/trash").status_code == 204
        attachments_url = f"/api/v1/quotation-versions/{quotation_id}/attachments"
        archived_attachment = next(row for row in client.get(attachments_url, params={"trashed": True}).raise_for_status().json()
                                   if row["id"] == attachment["id"])
        assert "审批" in archived_attachment["retention_reason"]
        assert client.post(f"/api/v1/attachments/{attachment['id']}/purge",
                           json={"trashed_at": archived_attachment["trashed_at"]}).status_code == 409
        assert client.get(original).status_code == 404
        preview = client.get(archived, params=params, headers=approver)
        assert preview.status_code == 200 and preview.json()["cell"] == "B1"
        raw = client.get(archived, params={**params, "download": True}, headers=approver)
        assert raw.content == file.getvalue() and raw.headers["Cache-Control"] == "private, no-store"
        assert client.get(archived, params=params, headers=requester).status_code == 403
        assert client.get(archived, params={"attachment_id": str(UUID(int=0))}, headers=approver).status_code == 404
        assert client.post(f"/api/v1/attachments/{attachment['id']}/restore").status_code == 204
        assert client.post(f"{base}/trash").status_code == 204
        protected = next(row for row in client.get("/api/v1/projects/trash").raise_for_status().json()
                         if row["id"] == project["id"])
        assert protected["purge_at"] is None and protected["retention_reason"]
        assert client.post(f"{base}/purge", json={"trashed_at": protected["trashed_at"]}).status_code == 409
        assert client.get(original, headers=buyer).status_code == 404
        assert client.get(f"{report_path}/download", headers=approver).status_code == 404
        assert client.get(archived, params=params, headers=approver).status_code == 404
        assert client.get(audits, headers=approver).status_code == 404
        assert client.post(f"{base}/restore").status_code == 204
        assert client.get(original, headers=buyer).content == file.getvalue()
        assert client.get(f"{report_path}/download", headers=approver).content == downloaded.content
        assert client.get(audits, params={"task_id": second["id"]}).json() == events

        another = client.post("/api/v1/projects", json={"name": "隔离项目", "category": "设备"}).json()
        assert client.get(f"/api/v1/projects/{another['id']}/approval-tasks", headers=approver).status_code == 404
        assert client.get(f"/api/v1/projects/{another['id']}/audit-events", headers=approver).status_code == 404
