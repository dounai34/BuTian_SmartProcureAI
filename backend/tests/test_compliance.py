from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.main import create_app
from app.modules.compliance.models import RiskRun
from app.modules.compliance.retrieval import calculate_review
from app.modules.documents.models import Attachment, ParseJob
from app.modules.evaluation.graph import build_graph
from app.modules.evaluation.matcher import EvidenceMatcher
from app.modules.evaluation.worker import process_one, process_run


def test_contract_review_scopes_evidence_and_records_human_decisions(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'compliance.sqlite3').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    command.upgrade(Config("alembic.ini"), "head")
    app = create_app(Settings(url, "test-buyer", "test-requester"))
    requester = {"Authorization": "Bearer test-requester"}
    policy = {
        "code": "PAYMENT", "title": "合同支付制度", "source": "支付制度.pdf，第 2 页",
        "effective_from": "2026-01-01", "effective_until": "2026-12-31",
        "clauses": [{"number": "第二条", "title": "预付款", "text": "预付款比例不得超过合同金额的 30%。"}],
    }

    with TestClient(app, headers={"Authorization": "Bearer test-buyer"}) as client:
        def new_project(name):
            response = client.post("/api/v1/projects", json={"name": name, "category": "设备"})
            assert response.status_code == 201
            return f"/api/v1/projects/{response.json()['id']}"

        base = new_project("合同审查演示")
        other = new_project("另一采购项目")
        policies = f"{base}/policy-versions"
        assert client.post(policies, json=policy, headers=requester).status_code == 404
        for published, path, start in [(True, policies, "2026-01-01"), (True, policies, "2027-01-01"),
                                       (False, policies, "2026-08-01"), (True, f"{other}/policy-versions", "2026-01-01")]:
            payload = {**policy, "effective_from": start, "effective_until": "2028-01-01" if start > "2026-12-31" else "2026-12-31"}
            draft = client.post(path, json=payload)
            assert draft.status_code == 201
            row = draft.json()
            if row["version"] == 1 and path == policies:
                applicable = row
            if published:
                publish = client.post(f"/api/v1/policy-versions/{row['id']}/publish")
                assert publish.status_code == 200 and publish.json()["published_by"] == "buyer-demo"
        assert client.get(policies, headers=requester).status_code == 404

        requirement = client.post(f"{base}/requirement-versions", json={
            "due_date": "2027-01-31",
            "items": [{"title": "设备", "specification": "含保修", "quantity": 1, "unit": "台"}],
        }).json()
        assert client.post(f"/api/v1/requirement-versions/{requirement['id']}/publish").status_code == 200

        def new_quote(project, name):
            response = client.post(f"{project}/quotations", json={
                "supplier_name": name, "version": {"amount": "1000", "tax_included": True, "delivery_days": 10},
            })
            assert response.status_code == 201
            return response.json()["versions"][0]["id"]

        chosen = new_quote(base, "甲供应商")
        empty = new_quote(base, "乙供应商")
        outside = new_quote(other, "外部供应商")
        evaluation = client.post(f"{base}/evaluation-runs", json={})
        assert evaluation.status_code == 202
        risk_url = f"{base}/risk-review-runs"
        payload = {"evaluation_run_id": evaluation.json()["id"], "as_of": "2026-12-31"}
        assert client.post(risk_url, json=payload).status_code == 409
        assert process_one(app.state.engine, build_graph(EvidenceMatcher()))
        assert client.post(f"{other}/risk-review-runs", json=payload).status_code == 409
        assert client.post(risk_url, json={**payload, "as_of": "2025-12-31"}).status_code == 409

        now = datetime.now(timezone.utc)
        attachments = {}
        with Session(app.state.engine) as session:
            for version in (chosen, empty, outside):
                evidence_id = str(uuid4())
                attachment = Attachment(
                    quotation_version_id=UUID(version), name="合同.pdf", media_type="application/pdf",
                    size=1, sha256=evidence_id, object_key=evidence_id, storage_backend="oss",
                )
                session.add(attachment)
                session.flush()
                session.add(ParseJob(
                    attachment_id=attachment.id, status="READY", next_run_at=now,
                    deadline=now + timedelta(minutes=30),
                    evidence=[{"id": evidence_id, "page": 3, "text": "本合同预付款比例为合同金额的 50%。"}],
                ))
                attachments[version] = (str(attachment.id), evidence_id)
            session.commit()

        assert client.post(risk_url, json={**payload, "attachment_ids": [attachments[outside][0]]}).status_code == 422
        response = client.post(risk_url, json={**payload, "attachment_ids": [attachments[chosen][0]]})
        assert response.status_code == 202
        initial = response.json()
        assert initial["status"] == "QUEUED"
        engine = app.state.engine
        assert process_run(engine, RiskRun, lambda snapshot: calculate_review(engine, snapshot))
        assert not process_run(engine, RiskRun, lambda snapshot: calculate_review(engine, snapshot))

        run_url = f"/api/v1/risk-review-runs/{initial['id']}"
        assert client.get(run_url, headers=requester).status_code == 404
        run = client.get(run_url).json()
        assert run["status"] == "COMPLETED"
        assert run["snapshot_hash"] == initial["snapshot_hash"]
        clause_id = applicable["clauses"][0]["id"]
        assert [clause["id"] for clause in run["snapshot"]["clauses"]] == [clause_id]
        evidence = next(row["evidence"][0] for row in run["snapshot"]["candidates"] if row["quotation_version_id"] == chosen)
        assert (evidence["id"], evidence["filename"], evidence["page"]) == (attachments[chosen][1], "合同.pdf", 3)
        findings = {row["quotation_version_id"]: row["findings"][0] for row in run["result"]["candidates"]}
        assert findings[chosen]["status"] == findings[empty]["status"] == "UNKNOWN"
        assert findings[chosen]["candidate_evidence_ids"] == [evidence["id"]]
        assert findings[empty]["reason"] == "NO_CONTRACT"
        assert run["result"]["retrieval_mode"] == "LEXICAL"

        decisions = f"{run_url}/decisions"
        decision = {"quotation_version_id": chosen, "clause_id": clause_id, "verdict": "RISK", "note": "预付款比例为 50%"}
        assert client.post(decisions, json=decision).status_code == 422
        assert client.post(decisions, json={**decision, "evidence_ids": [attachments[empty][1]]}).status_code == 422
        accepted = client.post(decisions, json={**decision, "evidence_ids": [evidence["id"]]})
        assert accepted.status_code == 201
        assert accepted.json()["reviewed_by"] == "buyer-demo"
        assert accepted.json()["reviewed_at"]
        assert client.post(decisions, json={**decision, "verdict": "UNKNOWN", "note": "等待合同更新"}).status_code == 201
        revised = client.get(run_url).json()
        assert [record["verdict"] for record in revised["decisions"]] == ["RISK", "UNKNOWN"]
        assert revised["result"] == run["result"]
