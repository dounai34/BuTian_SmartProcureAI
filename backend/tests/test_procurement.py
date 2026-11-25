from decimal import Decimal

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app


def test_procurement_milestone(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'procurement.sqlite3').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    command.upgrade(Config("alembic.ini"), "head")
    settings = Settings(url, "test-buyer", "test-requester")
    buyer = {"Authorization": "Bearer test-buyer"}
    requester = {"Authorization": "Bearer test-requester"}

    with TestClient(create_app(settings)) as client:
        assert client.get("/api/v1/projects").status_code == 401
        created = client.post(
            "/api/v1/projects",
            headers=requester,
            json={"name": "办公设备采购", "category": "设备"},
        )
        assert created.status_code == 201
        project_url = f"/api/v1/projects/{created.json()['id']}"
        assert client.get(project_url, headers=buyer).status_code == 200

        requirement = client.post(
            f"{project_url}/requirement-versions",
            headers=requester,
            json={
                "due_date": "2027-01-31",
                "items": [
                    {"title": "显示器", "specification": "27 英寸", "quantity": "10", "unit": "台"},
                ],
            },
        )
        assert requirement.status_code == 201
        draft = requirement.json()
        endpoint = f"/api/v1/requirement-versions/{draft['id']}"
        publish_url = endpoint + "/publish"
        first_item = draft["items"][0]
        edit = {"due_date": draft["due_date"], "draft_revision": draft["draft_revision"], "items": [
            {"title": "支架", "specification": "可升降", "quantity": "10", "unit": "件"},
            {**{field: first_item[field] for field in ("id", "title", "specification", "unit")}, "quantity": "12"},
        ]}
        assert client.post(endpoint + "/copy", headers=requester).status_code == 409
        assert client.put(endpoint, headers=requester, json={**edit, "items": [edit["items"][1]] * 2}).status_code == 422
        replay_headers = {**requester, "Idempotency-Key": "edit-draft"}
        saved = client.put(endpoint, headers=replay_headers, json=edit)
        assert saved.status_code == 200, saved.text
        edited = saved.json()
        assert edited["version"] == 1 and edited["draft_revision"] == 2
        assert edited["items"][1]["id"] == first_item["id"] and Decimal(edited["items"][1]["quantity"]) == Decimal(12)
        assert client.put(endpoint, headers=replay_headers, json=edit).json() == edited
        assert client.put(endpoint, headers=requester, json=edit).status_code == 409

        edit = {**edit, "draft_revision": edited["draft_revision"], "items": [edit["items"][1]]}
        trimmed = client.put(endpoint, headers=requester, json=edit).json()
        assert [(row["id"], row["position"]) for row in trimmed["items"]] == [(first_item["id"], 1)]
        assert client.post(publish_url, headers=requester).status_code == 403
        assert client.post(publish_url, headers=buyer, params={"draft_revision": 2}).status_code == 409
        published = client.post(publish_url, headers=buyer, params={"draft_revision": 3})
        assert published.status_code == 200
        assert published.json()["published_by"] == "buyer-demo"
        assert published.json()["published_at"]
        assert client.post(publish_url, headers=buyer).json() == published.json()
        assert client.put(endpoint, headers=buyer, json={**edit, "draft_revision": 3}).status_code == 409

        retry = {**requester, "Idempotency-Key": "copy-published"}
        copied = client.post(endpoint + "/copy", headers=retry)
        assert copied.status_code == 201, copied.text
        latest = copied.json()
        assert client.post(endpoint + "/copy", headers=retry).json() == latest
        assert latest["version"] == 2 and latest["copied_from_version"] == 1 and latest["published_at"] is None
        assert latest["items"][0]["id"] != first_item["id"]
        clone_url = f"/api/v1/requirement-versions/{latest['id']}"
        assert client.put(clone_url, headers=requester, json={**edit, "draft_revision": 1}).status_code == 422

        quote_body = {
            "supplier_name": "演示供应商",
            "version": {"amount": "23456.78", "tax_included": True, "delivery_days": 10},
        }
        assert client.post(f"{project_url}/quotations", headers=requester, json=quote_body).status_code == 403
        quote = client.post(f"{project_url}/quotations", headers=buyer, json=quote_body)
        assert quote.status_code == 201
        assert client.post(f"{project_url}/quotations", headers=buyer, json=quote_body).status_code == 409
        changed = client.post(
            f"/api/v1/quotations/{quote.json()['id']}/versions",
            headers=buyer,
            json={**quote_body["version"], "amount": "23000.00"},
        )
        assert changed.status_code == 201
        assert changed.json()["version"] == 2

        private = client.post(
            "/api/v1/projects", headers=buyer, json={"name": "采购员项目", "category": "设备"},
        ).json()
        assert client.get(f"/api/v1/projects/{private['id']}", headers=requester).status_code == 404
        assert [project["id"] for project in client.get("/api/v1/projects", headers=requester).json()] == [
            created.json()["id"],
        ]

        trash_list = "/api/v1/projects/trash"
        assert client.get(trash_list, headers=requester).status_code == 403
        assert client.post(f"{project_url}/trash", headers=requester).status_code == 403
        assert client.post(f"{project_url}/trash", headers=buyer).status_code == 204
        [trashed] = client.get(trash_list, headers=buyer).json()
        assert trashed["id"] == created.json()["id"] and trashed["trashed_at"]
        assert client.post(f"{project_url}/trash", headers=buyer).status_code == 204
        assert client.get(trash_list, headers=buyer).json() == [trashed]
        assert client.get("/api/v1/projects", headers=requester).json() == []
        assert client.get(project_url, headers=buyer).status_code == 404
        assert client.get(f"{project_url}/evaluation-runs", headers=buyer).status_code == 404
        assert client.get(f"{project_url}/approval-tasks", headers=buyer).status_code == 404
        assert client.post(publish_url, headers=buyer).status_code == 404
        assert client.post(f"/api/v1/quotations/{quote.json()['id']}/versions",
                           headers=buyer, json=quote_body["version"]).status_code == 404

    with TestClient(create_app(settings)) as client:
        assert client.get(trash_list, headers=buyer).json() == [trashed]
        assert client.post(f"{project_url}/restore", headers=requester).status_code == 403
        assert client.post(f"{project_url}/restore", headers=buyer).status_code == 204
        assert client.post(f"{project_url}/restore", headers=buyer).status_code == 204
        assert client.get(trash_list, headers=buyer).json() == []
        stored = client.get(project_url, headers=buyer).json()
        assert stored["requirements"][0]["copied_from_version"] == 1
        assert stored["requirements"][0]["published_at"] is None
        assert stored["requirements"][1]["published_by"] == "buyer-demo"
        audit = client.get(project_url + "/audit-events", headers=buyer).raise_for_status().json()
        assert {"REQUIREMENT_DRAFT_UPDATED", "REQUIREMENT_DRAFT_COPIED"} <= {row["action"] for row in audit}
        assert [version["amount"] for version in stored["quotations"][0]["versions"]] == [
            "23456.78", "23000.00",
        ]
