import os
from datetime import datetime, timedelta, timezone

import pytest
from uuid import UUID

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.main import create_app
from app.modules.compliance.retrieval import calculate_review
from app.modules.compliance.models import RiskRun
from app.modules.documents.models import Attachment, ParseJob
from app.modules.evaluation.graph import build_graph
from app.modules.evaluation.matcher import EvidenceMatcher
from app.modules.evaluation.service import UTC8
from app.modules.evaluation.worker import process_one, process_run
from app.modules.procurement.supplier_master import CREDIT_ALPHABET, CREDIT_WEIGHTS


@pytest.mark.parametrize('dialect', ['sqlite', 'postgresql'])
def test_rules_qualifications_scopes_and_audit(tmp_path, monkeypatch, dialect):
    url = os.getenv('SMARTPROCURE_GOVERNANCE_TEST_DATABASE_URL') if dialect == 'postgresql' else None
    if dialect == 'postgresql' and not url:
        pytest.skip('未配置独立的 PostgreSQL 验证库')
    url = url or f"sqlite:///{(tmp_path / 'governance.sqlite3').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    command.upgrade(Config("alembic.ini"), "head")
    app = create_app(Settings(url, "buyer", "", approver_key="approver", admin_key="admin"))
    today = datetime.now(UTC8).date()
    yesterday = today - timedelta(days=1)
    prior = today - timedelta(days=30)
    buyer = {"Authorization": "Bearer buyer"}
    admin = {"Authorization": "Bearer admin"}

    with TestClient(app, headers=buyer) as client:
        def post(path, body=None, status=201, **kwargs):
            response = client.post("/api/v1" + path, json=body, **kwargs)
            assert response.status_code == status, response.text
            return response.json() if response.content else None

        project = post("/projects", {"name": "合成采购", "category": "办公设备"})
        outside = post("/projects", {"name": "服务采购", "category": "维护服务"})
        base = "/projects/" + project["id"]
        org = post("/organizations", {"name": "外部测试组织"}, headers=admin)
        foreign = post("/accounts", {"name": "org-two-buyer", "display_name": "外部", "role": "buyer",
                                    "organization_id": org["id"]}, headers=admin)
        other_headers = {"Authorization": "Bearer " + foreign["access_key"]}
        assert client.get("/api/v1/organization/audit-events", headers=other_headers).json() == []
        assert client.get("/api/v1" + base + "/audit-events", headers=other_headers).status_code == 404

        rule_body = {"code":"DEVICE","name":"设备准入","category":"办公设备","tax_included":True,
                     "weights":{"price":100,"delivery":0,"technical":0},"required_qualifications":["资质 A"]}
        rule = post("/rule-sets", rule_body)
        post(base + "/evaluation-runs", {"rule_set_id": rule["id"]}, status=409)
        post("/rule-sets/" + rule["id"] + "/publish", status=200)
        rule_v2 = post("/rule-sets", {**rule_body, "required_qualifications":["资质 B"]})
        assert rule_v2["version"] == 2 and rule_v2["published_at"] is None

        org_policy = post("/organization/policy-versions", {
            "code":"SHARED","title":"设备采购制度","source":"合成文件第 1 页","category":"办公设备",
            "effective_from":prior.isoformat(),"clauses":[
                {"number":"1","title":"金额","text":"金额应低于采购上限。","required":True},
                {"number":"2","title":"培训","text":"可视情况提供培训。","required":False},
            ],
        })
        policy_url = "/organization/policy-versions/" + org_policy["id"] + "/publish"
        post(policy_url, status=404, headers=other_headers)
        post(policy_url, status=200)
        post(policy_url, status=200)
        assert client.get("/api/v1/projects/" + outside["id"] + "/policy-versions").json() == []
        assert client.get("/api/v1/projects/" + outside["id"] + "/rule-sets").json() == []
        assert len(client.get("/api/v1" + base + "/rule-sets").json()) == 1

        req = post(base + "/requirement-versions", {"due_date":today.isoformat(),"items":[
            {"title":"金额","specification":"预算内","quantity":1,"unit":"件"},
        ]})
        post("/requirement-versions/" + req["id"] + "/publish", status=200)
        candidates = {}
        for i, (label, amount, deadline) in enumerate([
            ("合格",1000,today),("过期",100,yesterday),("缺证",50,None),("无到期日",10,None),
        ]):
            prefix = f"91330100MA000000{i}"
            digit = CREDIT_ALPHABET[-sum(CREDIT_ALPHABET.index(c)*w for c,w in zip(prefix,CREDIT_WEIGHTS)) % 31]
            supplier = post("/supplier-master", {"name":label,"credit_code":prefix+digit})
            if label != "缺证":
                post(f"/supplier-master/{supplier['id']}/qualifications", {
                    "name":"资质 A","certificate_number":str(i),"issuer":"合成机构",
                    "valid_from":prior.isoformat(),"valid_until":deadline.isoformat() if deadline else None,
                    "source":"合成证书第 2 页",
                })
            quote = post(base + "/quotations", {"supplier_name":label,"supplier_id":supplier["id"],
                         "version":{"amount":str(amount),"delivery_days":3,"tax_included":True}})
            candidates[label] = quote["versions"][0]["id"]
        with Session(app.state.engine) as db:
            now = datetime.now(timezone.utc)
            attachment = Attachment(name="合成报价.xlsx", quotation_version_id=UUID(candidates["合格"]),
                                    size=1, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                    object_key="fixture", sha256="0"*64, storage_backend="oss")
            db.add(attachment)
            db.flush()
            evidence_id = "00000000-0000-0000-0000-000000000100"
            attachment_id = str(attachment.id)
            db.add(ParseJob(attachment_id=attachment.id,status="READY",next_run_at=now,deadline=now,
                            evidence=[{"id":evidence_id,"text":"合同金额为 1000 元","sheet":"报价","cell":"B2"}]))
            db.commit()

        post(base + "/evaluation-runs", {"rule_set_id": rule_v2["id"]}, status=422)
        run = post(base + "/evaluation-runs", {"rule_set_id": rule["id"]}, status=202)
        graph = build_graph(EvidenceMatcher())
        assert process_one(app.state.engine, graph)
        result_path = "/evaluation-runs/" + run["id"]
        reviewed = post(result_path + "/reviews", {"findings":[{"quotation_version_id":candidates["合格"],
                        "requirement_item_id":req["items"][0]["id"],"verdict":"PASS","note":"报价证据","evidence_ids":[evidence_id]}]}, status=202)
        assert process_one(app.state.engine, graph)
        detail = client.get("/api/v1/evaluation-runs/" + reviewed["id"]).json()
        assert detail["snapshot"]["rule_set"]["version"] == 1
        assert detail["snapshot"]["weights"]["price"] == 100
        by_id = {row["quotation_version_id"]: row for row in detail["result"]["candidates"]}
        assert {label:by_id[uid]["eligibility"] for label,uid in candidates.items()} == {
            "合格":"ELIGIBLE","过期":"INELIGIBLE","缺证":"PENDING_REVIEW","无到期日":"PENDING_REVIEW",
        }
        assert detail["result"]["baselines"]["price"] == "1000.00"
        assert by_id[candidates["过期"]]["qualification_findings"][0]["certificates"][0]["source"] == "合成证书第 2 页"

        risk = post(base + "/risk-review-runs", {"evaluation_run_id": reviewed["id"], "as_of":today.isoformat(),
                    "attachment_ids":[attachment_id]}, status=202)
        assert process_run(app.state.engine, RiskRun, lambda snapshot: calculate_review(app.state.engine, snapshot))
        assert {row["required"] for row in risk["snapshot"]["clauses"]} == {True,False}
        submission = {"evaluation_run_id":reviewed["id"], "risk_run_id":risk["id"],
                      "quotation_version_id":candidates["合格"], "reason":"合成验证"}
        post(base + "/approval-tasks", submission, status=409)
        clause = next(row for row in risk["snapshot"]["clauses"] if row["required"])
        post(f"/risk-review-runs/{risk['id']}/decisions", {
            "quotation_version_id":candidates["合格"],"clause_id":clause["id"],"verdict":"NO_ISSUE",
            "evidence_ids":[evidence_id],"note":"已核对合同金额",
        })
        task = post(base + "/approval-tasks", submission)
        optional = next(row for row in task["snapshot"]["selected"]["risks"] if not row["required"])
        assert optional["verdict"] == "UNKNOWN"
        assert task["snapshot"]["evaluation"]["rule_set"]["id"] == rule["id"]
        events = client.get("/api/v1" + base + "/audit-events").json()
        seen = {row["action"] for row in events}
        assert {"PROJECT_CREATED","QUOTATION_CREATED","APPROVAL_SUBMITTED","RISK_REVIEWED","EVALUATION_REVIEWED"} <= seen
        organization_events = client.get("/api/v1/organization/audit-events").json()
        assert sum(event["action"] == "POLICY_PUBLISHED" for event in organization_events) == 1
        assert any(event["action"] == "QUALIFICATION_ADDED" and event["request_id"] for event in organization_events)
