"""Initialize an isolated portfolio demo with synthetic fixtures and human decisions."""
import argparse
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from hashlib import sha256
from io import BytesIO

from openpyxl import Workbook
from uuid import UUID

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.infra.database import make_engine
from app.main import create_app
from app.modules.approval.workflow import process_approval
from app.modules.compliance.models import RiskRun
from app.modules.compliance.retrieval import calculate_review
from app.modules.documents.models import Attachment, ParseJob
from app.modules.documents.parsers import XLSX, parse_xlsx
from app.modules.evaluation.graph import build_graph
from app.modules.evaluation.matcher import EvidenceMatcher
from app.modules.evaluation.worker import process_one, process_run


def initialize(path: Path):
    url = f"sqlite:///{path.as_posix()}"
    buyer, approver = "local-buyer-demo", "local-approver-demo"
    engine = make_engine(url)
    migration = Config("alembic.ini")
    with engine.connect() as connection:
        migration.attributes["connection"] = connection
        command.upgrade(migration, "head")
    engine.dispose()
    app = create_app(Settings(url, buyer, "local-requester-demo", approver, "local-admin-demo"))
    today = date.today().isoformat()
    with TestClient(app, headers={"Authorization": "Bearer " + buyer}) as client:
        def post(path, body=None, *, key=None):
            headers = {"Authorization": "Bearer " + key} if key else None
            response = client.post("/api/v1" + path, json=body, headers=headers)
            response.raise_for_status()
            return response.json()

        project = post("/projects", {"name": "办公设备比选（合成演示）", "category": "设备"})
        base = f"/projects/{project['id']}"
        requirement = post(base + "/requirement-versions", {"due_date": today, "items": [{
            "title": "报价上限", "specification": "报价不得超过人民币 1200 元", "quantity": 1, "unit": "台",
        }]})
        post(f"/requirement-versions/{requirement['id']}/publish")
        quotes = {}
        for name, amount, days in [("甲演示供应商", "1000", 10), ("乙演示供应商", "800", 12), ("丙演示供应商", "1500", 7)]:
            quote = post(base + "/quotations", {
                "supplier_name": name, "version": {"amount": amount, "tax_included": True, "delivery_days": days},
            })
            quotes[name] = quote["versions"][0]["id"]
        selected = quotes["甲演示供应商"]
        objects = path.with_name(path.name + '.objects')
        objects.mkdir()
        evidence_ids = {}
        attachment_ids = {}
        with Session(app.state.engine) as db:
            now = datetime.now(timezone.utc)
            for version, amount, days in [(selected, 1000, 10), (quotes["丙演示供应商"], 1500, 7)]:
                workbook = Workbook()
                workbook.active.title = "合成报价"
                workbook.active.append(["报价总额", amount])
                workbook.active.append(["交期（天）", days])
                workbook.active.append(["税口径", "含税"])
                buffer = BytesIO()
                workbook.save(buffer)
                workbook.close()
                content = buffer.getvalue()
                key = sha256(content).hexdigest()
                (objects / (key + ".xlsx")).write_bytes(content)
                attachment = Attachment(
                    quotation_version_id=UUID(version), media_type=XLSX, name="合成报价.xlsx",
                    size=len(content), sha256=key, object_key=key + ".xlsx", storage_backend="legacy",
                )
                db.add(attachment)
                db.flush()
                evidence, fields = parse_xlsx(attachment.id, content)
                evidence_ids[version] = evidence[0]["id"]
                attachment_ids[version] = str(attachment.id)
                db.add(ParseJob(attachment_id=attachment.id, status="READY", next_run_at=now,
                                deadline=now + timedelta(minutes=30), evidence=evidence, fields=fields))
            db.commit()
        evidence_id = evidence_ids[selected]
        attachment_id = attachment_ids[selected]
        graph = build_graph(EvidenceMatcher())
        run = post(base + "/evaluation-runs", {})
        process_one(app.state.engine, graph)
        final = post(f"/evaluation-runs/{run['id']}/reviews", {"findings": [
            {"quotation_version_id": selected, "requirement_item_id": requirement["items"][0]["id"],
             "verdict": "PASS", "note": "合成案例：报价 1000 元低于上限", "evidence_ids": [evidence_id]},
            {"quotation_version_id": quotes["丙演示供应商"], "requirement_item_id": requirement["items"][0]["id"],
             "verdict": "FAIL", "note": "合成案例：登记报价为 1500 元", "evidence_ids": [evidence_ids[quotes["丙演示供应商"]]]},
        ]})
        process_one(app.state.engine, graph)
        policy = post(base + "/policy-versions", {
            "code": "DEMO", "title": "演示采购制度", "source": "合成制度第 1 条", "effective_from": today,
            "clauses": [{"number": "第 1 条", "title": "合同金额", "text": "合同金额不得超过 1200 元。"}],
        })
        post(f"/policy-versions/{policy['id']}/publish")
        risk = post(base + "/risk-review-runs", {"evaluation_run_id": final["id"], "attachment_ids": [attachment_id]})
        process_run(app.state.engine, RiskRun, lambda snapshot: calculate_review(app.state.engine, snapshot))
        post(f"/risk-review-runs/{risk['id']}/decisions", {
            "quotation_version_id": selected, "clause_id": policy["clauses"][0]["id"],
            "verdict": "NO_ISSUE", "evidence_ids": [evidence_id], "note": "合成案例：金额低于预算",
        })
        task = post(base + "/approval-tasks", {
            "evaluation_run_id": final["id"], "risk_run_id": risk["id"], "quotation_version_id": selected,
            "reason": "合成案例：准入通过，合同金额符合预算",
        })
        process_approval(app.state.engine)
        post(f"/approval-tasks/{task['id']}/decisions", {
            "version": task["version"], "snapshot_hash": task["snapshot_hash"],
            "outcome": "APPROVE", "reason": "演示审批，确认预算及合同证据",
        }, key=approver)
        process_approval(app.state.engine)
        result = client.get(f"/api/v1/approval-tasks/{task['id']}").json()
        if not result["report"]:
            raise RuntimeError("演示数据的报告归档未完成")
        print("项目、评估、审批、报告:", project["id"], final["id"], task["id"], result["report"]["id"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path, help="独立 SQLite 文件")
    args = parser.parse_args()
    destination = args.database.resolve()
    if any(item.exists() for item in (destination, destination.with_name(destination.name + '.langgraph'),
                                       destination.with_name(destination.name + '.objects'))):
        parser.error("请选择尚未存在的 SQLite 文件")
    initialize(destination)
