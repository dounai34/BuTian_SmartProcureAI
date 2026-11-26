from datetime import datetime, timedelta, timezone
from io import BytesIO
from tempfile import SpooledTemporaryFile
from types import SimpleNamespace
from zipfile import ZipFile

import httpx
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.infra import object_store
from app.main import create_app
from app.modules.documents.mineru import MinerU
from app.modules.documents.models import ParseJob
from app.modules.documents.purge import process_attachment_purge
from app.modules.documents.worker import process_one


def test_attachment_pipeline(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'attachments.sqlite3').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("SMARTPROCURE_OBJECT_DIR", str(tmp_path / "objects"))
    monkeypatch.delenv("MINIO_ENDPOINT", raising=False)
    command.upgrade(Config("alembic.ini"), "head")
    objects = {}
    blocked_deletion = set()

    class FakeOSS:
        def __init__(self, config):
            assert config.region == "cn-hangzhou"

        def put_object(self, request):
            assert request.bucket == "unit-test-bucket"
            assert request.key.startswith("smartprocure/quotations/")
            objects[request.key] = request.body

        def is_object_exist(self, *, bucket, key):
            assert bucket == "unit-test-bucket"
            return key in objects

        def get_object(self, request):
            assert request.bucket == "unit-test-bucket"
            if request.key not in objects:
                raise FileNotFoundError(request.key)
            return SimpleNamespace(body=BytesIO(objects[request.key]))

        def delete_object(self, request):
            assert request.bucket == "unit-test-bucket"
            if request.key in blocked_deletion:
                raise PermissionError("simulated storage outage")
            objects.pop(request.key, None)

    def reject_disk_spool(self):
        raise AssertionError("Upload should stay in memory")

    monkeypatch.setattr(object_store.oss, "Client", FakeOSS)
    monkeypatch.setattr(SpooledTemporaryFile, "rollover", reject_disk_spool)
    monkeypatch.setenv("OSS_REGION", "cn-hangzhou")
    monkeypatch.setenv("OSS_BUCKET", "unit-test-bucket")
    monkeypatch.setenv("OSS_ACCESS_KEY_ID", "test-ak")
    monkeypatch.setenv("OSS_ACCESS_KEY_SECRET", "")
    app = create_app(Settings(url, "test-buyer", "test-requester"))
    buyer = {"Authorization": "Bearer test-buyer"}
    requester = {"Authorization": "Bearer test-requester"}
    workbook = Workbook()
    workbook.active.title = "报价单"
    workbook.active.append(["报价总额", 1280])
    workbook.active.append(["交期（天）", "=3+4"])
    workbook.active.append(["税口径", "含税"])
    raw = BytesIO()
    workbook.save(raw)
    workbook.close()

    with TestClient(app) as client:
        project = client.post(
            "/api/v1/projects", headers=buyer, json={"name": "测试", "category": "设备"},
        ).json()["id"]
        quote = client.post(
            f"/api/v1/projects/{project}/quotations", headers=buyer,
            json={
                "supplier_name": "供应商",
                "version": {"amount": "1500", "tax_included": True, "delivery_days": 7},
            },
        ).json()
        version = quote["versions"][0]["id"]
        path = f"/api/v1/quotation-versions/{version}/attachments"
        assert client.get(path, headers=requester).status_code == 404
        invalid = client.post(path, headers=buyer, files={"file": ("invalid.xlsx", b"invalid")})
        assert invalid.status_code == 422
        upload = {"file": ("报价单.xlsx", raw.getvalue())}
        unconfigured = client.post(path, headers=buyer, files=upload)
        assert unconfigured.status_code == 503
        assert "OSS_ACCESS_KEY_SECRET" in unconfigured.json()["detail"]
        assert not objects
        assert client.get(path, headers=buyer).json() == []
        monkeypatch.setenv("OSS_ACCESS_KEY_SECRET", "test-secret")
        created = client.post(path, headers=buyer, files=upload)
        assert created.status_code == 202
        file_id = created.json()["id"]
        assert created.json()["upload_outcome"] == "CREATED"
        repeated = client.post(path, headers=buyer, files={"file": ("改名后的报价单.xlsx", raw.getvalue())}).json()
        assert repeated["id"] == file_id
        assert repeated["upload_outcome"] == "REUSED"
        assert repeated["name"] == created.json()["name"]
        trash_url = f"/api/v1/attachments/{file_id}/trash"
        restore_url = f"/api/v1/attachments/{file_id}/restore"
        assert client.post(trash_url, headers=requester).status_code == 403
        assert client.post(trash_url, headers=buyer).status_code == 204
        assert client.get(path, headers=buyer).json() == []
        [trashed] = client.get(f"{path}?trashed=true", headers=buyer).json()
        assert trashed["id"] == file_id and trashed["trashed_at"]
        assert client.get(f"{path}?trashed=true", headers=requester).status_code == 403
        assert client.get(f"/api/v1/attachments/{file_id}/original", headers=buyer).status_code == 404
        assert client.post(path, headers=buyer, files=upload).status_code == 409
        assert not process_one(app.state.engine, app.state.storage, None)
        assert len(objects) == 1
        assert client.post(restore_url, headers=buyer).status_code == 204
        [active] = client.get(path, headers=buyer).json()
        assert active["id"] == file_id and active["trashed_at"] is None
        assert client.get(f"{path}?trashed=true", headers=buyer).json() == []
        assert process_one(app.state.engine, app.state.storage, None)
        assert not process_one(app.state.engine, app.state.storage, None)
        [result] = client.get(path, headers=buyer).json()
        assert result["status"] == "NEEDS_REVIEW"
        assert [(field["status"], field["value"]) for field in result["fields"]] == [
            ("EXTRACTED", "1280.00"), ("UNKNOWN", None), ("EXTRACTED", "含税"),
        ]
        assert result["evidence"][1]["sheet"] == "报价单"
        assert result["evidence"][1]["cell"] == "B2"
        original = f"/api/v1/attachments/{file_id}/original"
        assert client.get(original, headers=buyer).content == raw.getvalue()
        assert client.get(original, headers=requester).status_code == 404
        del objects[next(iter(objects))]
        assert client.get(original, headers=buyer).status_code == 404
        restored = client.post(path, headers=buyer, files=upload).json()
        assert restored["upload_outcome"] == "RESTORED"
        assert restored["id"] == file_id and restored["status"] == "NEEDS_REVIEW"
        assert client.get(original, headers=buyer).content == raw.getvalue()
        assert client.get(f"/api/v1/projects/{project}", headers=buyer).json()["quotations"][0]["versions"][0]["amount"] == "1500.00"

        pdf = b"%PDF-1.4 test fixture" + b" " * (2 * 1024 * 1024)
        response = client.post(path, headers=buyer, files={"file": ("quotation.pdf", pdf)})
        assert response.status_code == 202
        pdf_id = response.json()["id"]
        assert pdf_id != file_id
        assert response.json()["upload_outcome"] == "CREATED"
        assert {row["id"] for row in client.get(path, headers=buyer).json()} == {pdf_id, file_id}
        assert process_one(app.state.engine, app.state.storage, None)
        failed = next(row for row in client.get(path, headers=buyer).json() if row["id"] == pdf_id)
        assert failed["status"] == "FAILED"
        retry_url = f"/api/v1/attachments/{pdf_id}/retry"
        assert client.post(retry_url, headers=buyer).status_code == 202
        assert client.post(retry_url, headers=buyer).status_code == 409

        archive = BytesIO()
        with ZipFile(archive, "w") as package:
            package.writestr(
                "quotation_content_list.json",
                '[{"page_idx": 2, "text": "报价总额：人民币1,280.00元\\n交期：7天\\n税口径：含税"}]',
            )

        def mineru_response(request):
            if request.url.path.endswith("/file-urls/batch"):
                assert request.headers["Authorization"] == "Bearer test-token"
                return httpx.Response(200, json={
                    "code": 0, "data": {"batch_id": "batch-test", "file_urls": ["https://upload.aliyuncs.com/object"]},
                })
            if request.method == "PUT":
                assert "Authorization" not in request.headers
                assert request.content == pdf
                return httpx.Response(200)
            if request.url.path.endswith("/extract-results/batch/batch-test"):
                return httpx.Response(200, json={"code": 0, "data": {"extract_result": [{
                    "data_id": pdf_id, "state": "done", "full_zip_url": "https://cdn-mineru.openxlab.org.cn/result.zip",
                }]}})
            return httpx.Response(200, content=archive.getvalue())

        with httpx.Client(transport=httpx.MockTransport(mineru_response)) as mock_client:
            mineru = MinerU("test-token", mock_client)
            assert process_one(app.state.engine, app.state.storage, mineru)
            with Session(app.state.engine) as session:
                session.execute(update(ParseJob).where(ParseJob.status == "SUBMITTED").values(
                    next_run_at=datetime.now(timezone.utc),
                ))
                session.commit()
            assert process_one(app.state.engine, app.state.storage, mineru)
        results = {row["id"]: row for row in client.get(path, headers=buyer).json()}
        assert results[pdf_id]["status"] == "READY"
        assert results[pdf_id]["evidence"][0]["page"] == 3
        assert results[pdf_id]["fields"][0]["value"] == "1280.00"
        assert len(objects) == 3
        assert any(key.endswith(".mineru.zip") for key in objects)
        assert not (tmp_path / "objects").exists()

        pdf_path = f"/api/v1/attachments/{pdf_id}"
        purge_url = pdf_path + "/purge"
        assert client.post(purge_url, headers=buyer, json={"trashed_at": datetime.now(timezone.utc).isoformat()}).status_code == 409
        assert client.post(pdf_path + "/trash", headers=buyer).status_code == 204
        [trashed_pdf] = client.get(f"{path}?trashed=true", headers=buyer).json()
        payload = {"trashed_at": trashed_pdf["trashed_at"]}
        assert client.post(purge_url, headers=requester, json=payload).status_code == 403
        requested = client.post(purge_url, headers=buyer, json=payload)
        assert requested.status_code == 202 and requested.json()["purge_requested_at"]
        assert client.post(purge_url, headers=buyer, json=payload).json() == requested.json()
        assert client.post(pdf_path + "/restore", headers=buyer).status_code == 409
        assert client.post(path, headers=buyer, files={"file": ("quotation.pdf", pdf)}).status_code == 409

        pdf_key = next(key for key, value in objects.items() if value == pdf)
        blocked_deletion.add(pdf_key)
        assert process_attachment_purge(app.state.engine, app.state.storage, datetime.now(timezone.utc))
        [pending] = client.get(f"{path}?trashed=true", headers=buyer).json()
        assert pending["purge_retry_at"] and pending["id"] == pdf_id
        assert pdf_key + ".mineru.zip" not in objects and pdf_key in objects
        assert client.post(pdf_path + "/restore", headers=buyer).status_code == 409
        blocked_deletion.clear()
        assert process_attachment_purge(app.state.engine, app.state.storage, datetime.now(timezone.utc) + timedelta(minutes=2))
        assert pdf_key not in objects
        assert client.get(f"{path}?trashed=true", headers=buyer).json() == []
        assert client.post(pdf_path + "/restore", headers=buyer).status_code == 404
        audit = client.get(f"/api/v1/projects/{project}/audit-events?action=ATTACHMENT_PURGED", headers=buyer)
        assert [event["resource_id"] for event in audit.raise_for_status().json()] == [pdf_id]
        repeated_pdf = client.post(path, headers=buyer, files={"file": ("quotation.pdf", pdf)}).raise_for_status().json()
        assert repeated_pdf["id"] != pdf_id
