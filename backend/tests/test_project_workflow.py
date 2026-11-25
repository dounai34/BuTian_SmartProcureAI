from dataclasses import replace
from datetime import datetime, timedelta, timezone
from io import BytesIO
from zipfile import ZipFile

from fastapi.testclient import TestClient
import pytest
from openpyxl import Workbook, load_workbook
from pypdf import PdfReader, PdfWriter
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.modules.approval.checkpoints import approval_checkpointer
from app.modules.approval.workflow import process_approval
from app.modules.compliance.models import RiskRun
from app.modules.compliance.retrieval import calculate_review
from app.modules.documents.worker import process_one as parse_one
from app.modules.documents.models import ParseJob
from app.modules.evaluation.matcher import EvidenceMatcher
from app.modules.evaluation.worker import process_resumable, process_run
from app.modules.procurement.project_workflow import process_project_workflow
from app.modules.procurement.workflow_models import ProjectWorkflow
from test_completion_features import instance


@pytest.mark.parametrize('instance', ['sqlite', 'workflow-postgresql'], indirect=True)
def test_gap_tasks_and_workflow_complete_with_human_approval(instance, monkeypatch):
    settings = replace(instance.state.settings, approver_key="approver", admin_key="admin")
    instance.state.settings = settings
    engine = instance.state.engine
    with approval_checkpointer(engine, setup=True):
        pass
    admin = {"Authorization": "Bearer admin"}
    requester = {"Authorization": "Bearer requester"}
    approver = {"Authorization": "Bearer approver"}

    with TestClient(instance, headers={"Authorization": "Bearer buyer"}) as client:
        def post(path, payload=None, status=201, **kwargs):
            response = client.post("/api/v1" + path, json=payload, **kwargs)
            assert response.status_code == status, response.text
            return response.json() if response.content else None

        project = post("/projects", {"name": "流程验收", "category": "设备"}, headers=requester)
        root = "/projects/" + project["id"]
        workflow = root + "/workflow"
        gap_tasks = root + "/gap-tasks"
        def fetch(path, **kwargs):
            return client.get("/api/v1" + path, **kwargs).raise_for_status().json()

        def advance(expected):
            with Session(engine) as db:
                db.execute(update(ProjectWorkflow).values(next_run_at=datetime.now(timezone.utc)-timedelta(seconds=5)))
                db.commit()
            assert process_project_workflow(engine, settings)
            state = fetch(workflow)
            assert state["stage"] == expected, state
            return state

        post(workflow, {}, status=200)
        advance("PREPARE")
        detected = fetch(root + "/gaps")["items"]
        gap = next(item for item in detected if item["stage"] == "requirements")
        assigned = post(gap_tasks, {"key": gap["key"], "due_on": "2020-02-01", "assignee": "requester-demo"})
        submission = gap_tasks + "/" + assigned["id"]
        action = submission + "/actions"
        assert fetch(gap_tasks, headers=requester)[0]["assignee"] == "requester-demo"
        assert fetch('/inbox', headers=requester)[0]['kind'] == 'GAP_OVERDUE'
        assert client.post("/api/v1" + action, json={"action":"SUBMIT","version":1,"note":"冒充责任人"}).status_code == 403

        requirement = post(root + "/requirement-versions", {"due_date": "2028-02-01", "items": [
            {"title": "设备", "specification": "报价金额 1,200 元以内", "quantity": 1, "unit": "台",
             "technical_criterion": {"operator": "MAX", "maximum": 1200, "unit": "元"}},
        ]}, headers=requester)
        submit = post(action, {"action":"SUBMIT", "version":1, "note":"已录入需求草稿"}, status=200, headers=requester)
        assert submit["status"] == "SUBMITTED"
        assert client.post("/api/v1" + action, json={"action":"CLOSE","version":1,"note":"旧版本"}).status_code == 409
        returned = post(action, {"action":"RETURN","version":2,"note":"补上数量依据"}, status=200)
        assert returned["status"] == "OPEN"
        pdf = b"%PDF-1.4 supplemental evidence"
        uploaded = client.post("/api/v1" + submission + "/submission", data={"version": "3", "note": "已核对原件数量"},
                               files={"file": ("evidence.pdf", pdf)}, headers=requester)
        assert uploaded.status_code == 200, uploaded.text
        assert fetch('/inbox')[0]['kind'] == 'GAP_REVIEW'
        assert client.get("/api/v1" + submission + "/original/4").content == pdf
        closed = post(action, {"action":"CLOSE","version":4,"note":"核验通过"}, status=200)
        assert [entry["action"] for entry in closed["history"]] == ["ASSIGN", "SUBMIT", "RETURN", "SUBMIT", "CLOSE"]
        post("/requirement-versions/" + requirement["id"] + "/publish", status=200)

        supplier = post("/supplier-master", {"name": "合成企业", "credit_code": "0" * 18})
        performance = "/supplier-master/" + supplier["id"] + "/fulfillment"
        record = post(performance, {"kind":"DELIVERY_LATE","occurred_on":"2025-01-01","reference":"合同 T",
                                    "source":"交付记录第 1 页", "notes":"晚到两天"})
        original = performance + "/" + record["id"] + "/original"
        data = b"%PDF-1.4 synthetic fulfillment"
        uploaded = client.post("/api/v1" + original, files={"file": ("fulfillment.pdf", data)})
        assert uploaded.status_code == 200, uploaded.text
        assert client.post("/api/v1" + original, files={"file": ("different.pdf", data+b" different")}).status_code == 409
        assert client.get("/api/v1" + original, headers=requester).status_code == 403
        csv = b"kind,occurred_on,reference,source,notes\nACCEPTANCE_PASSED,2025-01-05,T,source,note\n"
        payload = {"file": ("performance.csv", csv)}
        assert client.post("/api/v1" + performance + "/import", files=payload).json() == {"added": 1, "skipped": 0}
        assert client.post("/api/v1" + performance + "/import", files=payload).json() == {"added": 0, "skipped": 1}
        assert client.post("/api/v1" + performance + "/import", files={"file": ("bad.csv", csv + b"bad,line\n")}).status_code == 422
        summary = fetch(performance + "/summary?from_on=2025-01-01&to_on=2025-02-01&late_threshold=80")
        assert summary["trend"][0]["sample_size"] == 2
        assert summary["checks"][0]["verdict"] == "FAIL"

        quote = post(root + "/quotations", {"supplier_name":"合成企业", "supplier_id":supplier["id"],
                                           "version":{"amount":"1000","tax_included":True,"delivery_days":10}})
        version = quote["versions"][0]["id"]
        wb = Workbook()
        for line in [("报价总额", 1000), ("交期（天）", 10), ("税口径","含税")]:
            wb.active.append(line)
        wb.active.append(['品名', '规格型号', '数量', '单位', '单价（人民币）'])
        wb.active.append(['设备', '工业版', 1, '台', 1000])
        wb.active.append(['备件', '通用', 2, '件', '=1000/2'])
        file = BytesIO()
        wb.save(file)
        wb.close()
        docs = "/api/v1/quotation-versions/" + version + "/attachments"
        response = client.post(docs, files={"file": ("contract.xlsx", file.getvalue())})
        assert response.status_code == 202, response.text
        advance("PREPARE")
        assert parse_one(engine, instance.state.storage, None)
        attachment = client.get(docs).json()[0]
        evidence = attachment["evidence"][0]["id"]
        lines = next(field for field in attachment['fields'] if field['key'] == 'quote_lines')
        assert lines['status'] == 'UNKNOWN' and lines['rows'][0]['unit_price'] == '1000.00'
        assert lines['rows'][1]['unit_price'] is None and lines['rows'][1]['cell'] == 'A6'
        preview = fetch(f'/evidence/{evidence}/preview?attachment_id={attachment["id"]}')
        assert preview['cell'] == 'B1' and preview['rows'][0]['values'][:2] == ['报价总额', '1000']
        evaluation = advance("EVALUATING")["evaluation_run_id"]
        assert process_resumable(engine, EvidenceMatcher())
        advance("EVALUATION_REVIEW")
        candidate = fetch("/evaluation-runs/" + evaluation)["snapshot"]["candidates"][0]
        assert candidate["fulfillment_metrics"]["late_rate"] == "100.00"
        assert candidate["fulfillment_metrics"]["acceptance_rate"] == '100.00'
        assert candidate["fulfillment_metrics"]["risks"][0]["record_ids"] == [record["id"]]
        assert client.get(f"/api/v1/evaluation-runs/{evaluation}/fulfillment/{record['id']}/original",
                          headers=requester).content == data
        reviewed = post("/evaluation-runs/" + evaluation + "/reviews", {"findings": [{
            "quotation_version_id": version, "requirement_item_id": requirement["items"][0]["id"],
            "verdict": "PASS", "note":"已核对报价", "evidence_ids":[evidence],
            "actual_value": "1000", "actual_unit": "元",
        }]}, status=202)
        assert advance("EVALUATING")["evaluation_run_id"] == reviewed["id"]
        assert process_resumable(engine, EvidenceMatcher())
        advance("CONTRACT_SELECTION")

        policy = post(root + "/policy-versions", {"code":"BUDGET","title":"预算规定","source":"制度第 1 页",
                     "effective_from":"2025-01-01",
                     "clauses":[{"number":"1","title":"金额","text":"合同金额不超过预算。"}]})
        post("/policy-versions/" + policy["id"] + "/publish", status=200)
        post(workflow, {"attachment_ids":[attachment["id"]]}, status=200)
        risk_id = advance("RISK_RUNNING")["risk_run_id"]
        assert process_run(engine, RiskRun, lambda snapshot: calculate_review(engine, snapshot))
        advance("RISK_REVIEW")
        contract_gap = next(item for item in fetch(root + "/gaps")["items"]
                            if item["stage"] == "compliance" and item["quotation_version_id"] == version)
        contract_task = post(gap_tasks, {"key": contract_gap["key"], "assignee": "requester-demo", "due_on": "2028-01-01"})
        post("/risk-review-runs/" + risk_id + "/decisions", {"quotation_version_id":version,
             "clause_id":policy["clauses"][0]["id"],"verdict":"NO_ISSUE","evidence_ids":[evidence],
             "note":"已核对合同与制度"})
        assert advance("APPROVAL_READY")["approval_task_id"] is None
        reviewers = {}
        for name in ("approver-demo", "parallel-reviewer", "final-reviewer"):
            if name == "approver-demo":
                reviewers[name] = approver
            else:
                account = post("/accounts", {"name": name, "display_name": name, "role": "approver"}, headers=admin)
                reviewers[name] = {"Authorization": "Bearer " + account["access_key"]}
            assert client.post("/api/v1" + root + "/members/" + name).status_code == 204
        post(root + "/access", {"approval_route": [["approver-demo", "parallel-reviewer"], ["final-reviewer"]]}, status=200)
        old_submission = {"evaluation_run_id": reviewed["id"], "risk_run_id": risk_id,
                          "quotation_version_id": version, "reason": "材料校验"}
        target = gap_tasks + "/" + contract_task["id"]
        contract_pdf = BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=595, height=842)
        writer.write(contract_pdf)
        contract_bytes = contract_pdf.getvalue()
        sent = client.post("/api/v1" + target + "/submission", data={"version": "1", "note": "补充合同"},
                           files={"file": ("supplement.pdf", contract_bytes)}, headers=requester)
        assert sent.status_code == 200, sent.text
        blocked = post(root + "/approval-tasks", old_submission, status=409)
        assert "等待采购人员复核" in blocked["message"]
        accepted = post(target + "/actions", {"action": "CLOSE", "version": 2, "note": "纳入审查", "purpose": "CONTRACT"}, status=200)
        promoted_id = accepted["history"][-1]["attachment_id"]
        blocked = post(root + "/approval-tasks", old_submission, status=409)
        assert "重新审查" in blocked["message"]
        assert advance("QUEUED")["evaluation_run_id"] == reviewed["id"]
        advance("CONTRACT_SELECTION")

        class SyntheticMinerU:
            def submit(self, attachment_id, raw):
                assert raw.startswith(b"%PDF-")
                return "fixture"
            def poll(self, batch, attachment_id):
                return [{"page_idx": 0, "text": "合同金额为人民币 1000 元。", "bbox": [10, 10, 700, 40]}], b"fixture"

        monkeypatch.setattr(instance.state.storage, "check_write_configuration", lambda: None)
        assert parse_one(engine, instance.state.storage, SyntheticMinerU())
        with Session(engine) as db:
            db.execute(update(ParseJob).where(ParseJob.status == "SUBMITTED")
                       .values(next_run_at=datetime.now(timezone.utc)-timedelta(seconds=5)))
            db.commit()
        assert parse_one(engine, instance.state.storage, SyntheticMinerU())
        replacement = advance("RISK_RUNNING")
        assert replacement["risk_run_id"] != risk_id and replacement["evaluation_run_id"] == reviewed["id"]
        assert fetch(workflow + "/history")[0]["snapshot"]["risk_run_id"] == risk_id
        risk_id = replacement["risk_run_id"]
        assert process_run(engine, RiskRun, lambda snapshot: calculate_review(engine, snapshot))
        promoted = next(row for row in client.get(docs).json() if row["id"] == promoted_id)
        post("/risk-review-runs/" + risk_id + "/decisions", {"quotation_version_id": version,
             "clause_id": policy["clauses"][0]["id"], "verdict": "NO_ISSUE", "evidence_ids": [promoted["evidence"][0]["id"]],
             "note": "已核对补交合同"})
        advance("APPROVAL_READY")
        task = post(root + "/approval-tasks", {"evaluation_run_id":reviewed["id"], "risk_run_id":risk_id,
                    "quotation_version_id":version, "reason":"已复核"})
        assert advance("APPROVAL")["approval_task_id"] == task["id"]
        assert process_approval(engine)
        decisions = "/approval-tasks/" + task["id"] + "/decisions"
        vote = {"version": 1, "snapshot_hash": task["snapshot_hash"], "outcome": "APPROVE", "reason": "同意"}
        assert fetch('/inbox', headers=reviewers["parallel-reviewer"])[0]['kind'] == 'APPROVAL'
        assert fetch('/inbox', headers=reviewers["final-reviewer"]) == []
        assert client.post("/api/v1" + decisions, json=vote, headers=reviewers["final-reviewer"]).status_code == 403
        first = post(decisions, vote, status=200, headers=approver)
        assert first["status"] == "PENDING" and first["pending_approvers"] == ["parallel-reviewer"]
        withdrawn = post("/approval-tasks/" + task["id"] + "/withdraw",
                         {"version": first["version"], "snapshot_hash": first["snapshot_hash"], "reason": "补充说明"},
                         status=200)
        assert withdrawn["status"] == "WITHDRAWN" and withdrawn["report"] is None
        assert {row["actor"] for row in withdrawn["reviewers"] if row["outcome"] == "APPROVE"} == {"approver-demo"}
        assert fetch('/inbox', headers=reviewers["parallel-reviewer"]) == []
        assert client.post("/api/v1" + decisions, json={**vote, "version": 2}, headers=reviewers["parallel-reviewer"]).status_code == 409
        assert process_approval(engine)
        assert advance("APPROVAL_READY")["evaluation_run_id"] == reviewed["id"]
        task = post(root + "/approval-tasks", {"evaluation_run_id": reviewed["id"], "risk_run_id": risk_id,
                                             "quotation_version_id": version, "reason": "更新说明后重新送审"})
        decisions = "/approval-tasks/" + task["id"] + "/decisions"
        vote = {**vote, "snapshot_hash": task["snapshot_hash"]}
        assert advance("APPROVAL")["approval_task_id"] == task["id"]
        assert process_approval(engine)
        project = fetch(root)
        edited = client.put("/api/v1" + root, json={
            "name": "采购项目更名后仍可批准", "category": project["category"], "settings_revision": project["settings_revision"],
        }).raise_for_status().json()
        assert edited["name"] != project["name"]
        post(decisions, vote, status=200, headers=approver)
        replay = {**reviewers["parallel-reviewer"], "Idempotency-Key": "parallel-vote"}
        second = post(decisions, {**vote, "version": 2}, status=200, headers=replay)
        assert second["status"] == "PENDING" and second["pending_approvers"] == ["final-reviewer"]
        assert post(decisions, {**vote, "version": 2}, status=200, headers=replay) == second
        assert fetch('/inbox', headers=reviewers["final-reviewer"])[0]['id'] == task["id"]
        final = post(decisions, {**vote, "version": 3}, status=200, headers=reviewers["final-reviewer"])
        assert final["status"] == "APPROVED" and len(final["reviewers"]) == 3
        advance("REPORT")
        assert process_approval(engine)
        report_id = advance("COMPLETED")["report_id"]
        report = client.get("/api/v1/reports/" + report_id + "/download").text
        assert "迟交率 100.00%" in report and "逐级签署" in report
        assert project["name"] in report and edited["name"] not in report
        download = "/api/v1/reports/" + report_id + "/download"
        pdf = PdfReader(BytesIO(client.get(download + "?format=pdf").raise_for_status().content))
        assert "采购比选报告" in pdf.pages[0].extract_text()
        doc = client.get(download + "?format=docx").raise_for_status().content
        with ZipFile(BytesIO(doc)) as document:
            xml = document.read('word/document.xml').decode()
            assert 'final-reviewer' in xml and '审批结论' in xml
        archive = client.post("/api/v1" + root + "/reports/export", json={"report_ids": [report_id], "format": "xlsx"})
        with ZipFile(BytesIO(archive.raise_for_status().content)) as bundle:
            with bundle.open(bundle.namelist()[0]) as stream:
                workbook = load_workbook(BytesIO(stream.read()))
                assert workbook["审批结论"]["A4"].value == "final-reviewer"
                workbook.close()
        archived_pdf = f"/api/v1/approval-tasks/{task['id']}/evidence/{promoted['evidence'][0]['id']}/preview"
        attachment_params = {"attachment_id": promoted_id}
        assert client.post(f"/api/v1/attachments/{promoted_id}/trash").status_code == 204
        response = client.get(archived_pdf, params=attachment_params, headers=approver).raise_for_status()
        annotations = PdfReader(BytesIO(response.content)).pages[0]["/Annots"]
        assert annotations[0].get_object()["/Subtype"] == "/Highlight"
        response = client.get(archived_pdf, params={**attachment_params, "download": True}, headers=approver)
        assert response.content == contract_bytes and response.headers["Content-Disposition"].startswith("attachment")
        assert client.post(f"/api/v1/attachments/{promoted_id}/restore").status_code == 204
        post(workflow, {"restart":"evaluation"}, status=200)
        history = fetch(workflow + "/history")
        assert history[0]["snapshot"]["report_id"] == report_id
        assert history[0]["snapshot"]["stage"] == "COMPLETED"
        current = advance("EVALUATING")["evaluation_run_id"]
        assert process_resumable(engine, EvidenceMatcher())
        advance("EVALUATION_REVIEW")
        workbook = Workbook()
        workbook.active.append(["报价总额", 1080])
        updated_file = BytesIO()
        workbook.save(updated_file)
        workbook.close()
        supplement = client.post(docs + "?purpose=QUOTATION", files={"file": ("correction.xlsx", updated_file.getvalue())})
        assert supplement.status_code == 202
        advance("QUEUED")
        advance("PREPARE")
        assert parse_one(engine, instance.state.storage, None)
        next_evaluation = advance("EVALUATING")["evaluation_run_id"]
        assert next_evaluation != current
        snapshot = fetch("/evaluation-runs/" + next_evaluation)["snapshot"]
        references = {row["id"] for row in snapshot["candidates"][0]["attachments"]}
        assert supplement.json()["id"] in references and promoted_id not in references
        changed = client.put("/api/v1" + root, json={
            "name": edited["name"], "category": "新采购品类", "settings_revision": edited["settings_revision"],
        }).raise_for_status().json()
        assert changed["category"] == "新采购品类"
        blocked = post(root + "/approval-tasks", {**old_submission, "risk_run_id": risk_id}, status=409)
        assert "项目品类已变化" in blocked["message"]
        blocked = post(root + "/risk-review-runs", {"evaluation_run_id": reviewed["id"]}, status=409)
        assert "项目品类已变化" in blocked["message"]
        refreshed = advance("QUEUED")
        assert refreshed["evaluation_run_id"] is None
        assert fetch(workflow + "/history")[0]["snapshot"]["evaluation_run_id"] == next_evaluation
        assert client.get(download).text == report
