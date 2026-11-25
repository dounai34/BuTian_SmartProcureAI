from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app


def test_managed_accounts_project_access_and_supplier_scope(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'accounts.sqlite3').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    command.upgrade(Config("alembic.ini"), "head")
    app = create_app(Settings(url, "demo-buyer", "", admin_key="test-admin"))
    admin = {"Authorization": "Bearer test-admin"}
    demo = {"Authorization": "Bearer demo-buyer"}
    with TestClient(app) as client:
        def create(name, role):
            response = client.post("/api/v1/accounts", headers=admin, json={"name": name, "display_name": name, "role": role})
            assert response.status_code == 201, response.text
            assert response.headers["Cache-Control"] == "no-store"
            return {"Authorization": "Bearer " + response.json()["access_key"]}

        buyer = create("team-buyer", "buyer")
        approver = create("team-approver", "approver")
        auditor = create("team-auditor", "auditor")
        assert client.get("/api/v1/accounts", headers=buyer).status_code == 403
        assert all("access_key" not in row and "token_hash" not in row for row in client.get("/api/v1/accounts", headers=admin).json())
        private = client.post("/api/v1/projects", headers=buyer, json={"name": "授权项目", "category": "设备"}).json()
        outside = client.post("/api/v1/projects", headers=demo, json={"name": "其他项目", "category": "设备"}).json()
        path = f"/api/v1/projects/{private['id']}"
        outside_path = f"/api/v1/projects/{outside['id']}"
        for project, headers in [(path, buyer), (outside_path, demo)]:
            assert client.post(project + "/quotations", headers=headers, json={
                "supplier_name": "同名供应商", "version": {"amount": "500", "tax_included": True, "delivery_days": 1},
            }).status_code == 201
        assert client.get("/api/v1/suppliers", headers=buyer).json() == [{"name": "同名供应商", "project_count": 1}]
        versions = client.get("/api/v1/suppliers", params={"name": "同名供应商"}, headers=buyer).json()
        assert [row["project_id"] for row in versions] == [private["id"]]
        assert client.get(path + "/audit-events", headers=auditor).status_code == 404
        assert client.post(path + "/access", headers=buyer, json={"approver": "team-approver"}).status_code == 422
        for member in ("team-approver", "team-auditor"):
            assert client.post(path + "/members/" + member, headers=buyer).status_code == 204
        assert client.post(path + "/access", headers=buyer, json={"approver": "team-auditor"}).status_code == 422
        assert client.post(path + "/access", headers=buyer, json={"approver": "team-approver"}).status_code == 200
        assert client.get(path + "/access", headers=buyer).json()["approver"] == "team-approver"
        assert client.delete(path + "/members/team-approver", headers=buyer).status_code == 409
        assert client.get(path + "/audit-events", headers=auditor).status_code == 200
        assert client.get(path + "/approval-tasks", headers=auditor).status_code == 200
        assert client.get(outside_path + "/audit-events", headers=auditor).status_code == 404
        assert client.post(path + "/requirement-versions", headers=auditor, json={
            "due_date": "2027-01-31",
            "items": [{"title": "必备", "specification": "样例", "quantity": 1, "unit": "台"}],
        }).status_code == 403
        assert client.post(path + "/trash", headers=auditor).status_code == 403
        assert client.delete(path + "/members/team-auditor", headers=buyer).status_code == 204
        assert client.get(path + "/audit-events", headers=auditor).status_code == 404
        rotated = client.post("/api/v1/accounts/team-auditor/rotate-key", headers=admin)
        new_key = {"Authorization": "Bearer " + rotated.json()["access_key"]}
        assert client.get("/api/v1/me", headers=auditor).status_code == 401
        assert client.get("/api/v1/me", headers=new_key).status_code == 200
        assert client.post("/api/v1/accounts/team-auditor/status", headers=admin, json={"enabled": False}).status_code == 200
        assert client.get("/api/v1/me", headers=new_key).status_code == 401

        org = client.post("/api/v1/organizations", headers=admin, json={"name": "隔离组织"}).json()
        response = client.post("/api/v1/accounts", headers=admin, json={
            "name": "org-buyer", "display_name": "组织采购员", "role": "buyer", "organization_id": org["id"],
        })
        other_buyer = {"Authorization": "Bearer " + response.json()["access_key"]}
        assert client.post(path + "/members/org-buyer", headers=buyer).status_code == 422
        assert client.get(path, headers=other_buyer).status_code == 404
        assert client.post(path + "/members/team-approver/role", headers=buyer, json={"role": "buyer"}).status_code == 409
        assert client.post(outside_path + "/members/team-approver", headers=demo).status_code == 204
        assert client.post(outside_path + "/members/team-approver/role", headers=demo, json={"role": "buyer"}).status_code == 204
        assert client.get(path, headers=approver).json()["role"] == "approver"
        assert client.get(outside_path, headers=approver).json()["role"] == "buyer"
        assert client.get(outside_path + "/access", headers=approver).status_code == 200
        assert client.get(path + "/access", headers=approver).status_code == 403

        from app.modules.procurement.supplier_master import CREDIT_ALPHABET, CREDIT_WEIGHTS
        prefix = "91330100MA0000000"
        code = prefix + CREDIT_ALPHABET[-sum(CREDIT_ALPHABET.index(c) * w for c, w in zip(prefix, CREDIT_WEIGHTS)) % 31]
        data = {"name": "合成企业", "credit_code": code}
        result = client.post("/api/v1/supplier-master", headers=buyer, json=data)
        assert result.status_code == 201, result.text
        supplier = result.json()
        assert client.post("/api/v1/supplier-master", headers=buyer, json=data).status_code == 409
        assert client.get("/api/v1/supplier-master", headers=other_buyer).json() == []
        quote = client.get(path, headers=buyer).json()["quotations"][0]
        assert client.post(f"/api/v1/quotations/{quote['id']}/supplier", headers=buyer,
                           json={"supplier_id": supplier["id"]}).status_code == 204
        certificates = f"/api/v1/supplier-master/{supplier['id']}/qualifications"
        assert client.post(certificates, headers=buyer, json={
            "name": "资质示例", "certificate_number": "DEMO", "issuer": "示例单位", "source": "合成文件第 1 页",
            "valid_from": "2026-01-01", "valid_until": "2027-01-01",
        }).status_code == 201
        assert client.get(certificates, headers=other_buyer).status_code == 404
