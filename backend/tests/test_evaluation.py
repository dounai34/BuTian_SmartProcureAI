from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.main import create_app
from app.modules.documents.models import Attachment, ParseJob
from app.modules.evaluation.graph import build_graph
from app.modules.evaluation.worker import process_one


class FixtureMatcher:
    def suggest(self, profile, items, evidence):
        suggestions = {items[0]["id"]: [evidence[0]["id"]]} if evidence else {}
        return {"status": "COMPLETED", "suggestions": suggestions}


def test_technical_gate_keeps_incompatible_evidence_unknown_and_blocks_out_of_range():
    from app.modules.evaluation.rules import evaluate_candidate, score_candidates

    item = {"id": "item", "required": True, "technical_criterion": {"operator": "RANGE", "minimum": "10",
                                                                     "maximum": "20", "unit": "kg"}}
    facts = {"quotation_version_id": "quote", "amount": "100", "tax_included": True, "delivery_days": 1}
    review = {"requirement_item_id": "item", "evidence_ids": ["excerpt"], "verdict": "PASS",
              "actual_value": "9", "actual_unit": "lb"}
    candidate = {**facts, "reviews": [review]}
    matching = {"suggestions": {}}
    for value, unit, expected in (("9", "lb", "PENDING_REVIEW"), ("9", "kg", "INELIGIBLE"),
                                  ("NaN", "kg", "PENDING_REVIEW"), ("20", "kg", "ELIGIBLE")):
        review.update(actual_value=value, actual_unit=unit)
        finding = evaluate_candidate([item], candidate, matching)
        assert finding["eligibility"] == expected
        result = score_candidates({"weights": {"price": 0, "delivery": 100, "technical": 0},
                                   "candidates": [candidate], "tax_included": True}, [finding])
        assert (result["candidates"][0]["rank"] == 1) == (expected == "ELIGIBLE")


def test_evaluation_revisions_gate_scoring_and_preserve_history(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'evaluation.sqlite3').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    command.upgrade(Config("alembic.ini"), "head")
    app = create_app(Settings(url, "test-buyer", "test-requester"))
    buyer = {"Authorization": "Bearer test-buyer"}
    requester = {"Authorization": "Bearer test-requester"}

    with TestClient(app, headers=buyer) as client:
        project = client.post("/api/v1/projects", json={"name": "评估测试", "category": "设备"}).json()
        project_url = f"/api/v1/projects/{project['id']}"
        path = f"{project_url}/evaluation-runs"
        assert client.post(path, json={}).status_code == 409
        requirement = client.post(f"{project_url}/requirement-versions", json={
            "due_date": "2027-01-31",
            "items": [
                {"title": "强制规格", "specification": "27 英寸", "quantity": 1, "unit": "台"},
                {"title": "升降功能", "specification": "可升降", "quantity": 1, "unit": "台", "required": False},
            ],
        }).json()
        publish = client.post(f"/api/v1/requirement-versions/{requirement['id']}/publish")
        assert publish.status_code == 200
        assert client.post(path, json={}).status_code == 409
        assert client.post(path, json={"weights": {"price": 80, "delivery": 30, "technical": 20}}).status_code == 422

        candidates = {}
        for supplier, amount, days in [("A", "1000", 10), ("B", "100", 1), ("C", "1", 1), ("D", "900", 8)]:
            quotation = client.post(f"{project_url}/quotations", json={
                "supplier_name": supplier,
                "version": {"amount": amount, "tax_included": True, "delivery_days": days},
            }).json()
            candidates[supplier] = quotation["versions"][0]["id"]

        evidence_ids = {supplier: uuid4() for supplier in candidates}
        with Session(app.state.engine) as session:
            now = datetime.now(timezone.utc)
            for supplier, version_id in candidates.items():
                identifier = str(evidence_ids[supplier])
                attachment = Attachment(
                    quotation_version_id=UUID(version_id), name=f"{supplier}.xlsx",
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    size=10, sha256=identifier, object_key=identifier, storage_backend="oss",
                )
                session.add(attachment)
                session.flush()
                session.add(ParseJob(
                    attachment_id=attachment.id, status="READY", next_run_at=now,
                    deadline=now + timedelta(minutes=30),
                    evidence=[{"id": identifier, "sheet": "报价", "cell": "B2", "text": f"{supplier} 的规格说明"}],
                ))
            session.commit()

        assert client.post(path, json={}, headers=requester).status_code == 403
        created = client.post(path, json={})
        assert created.status_code == 202
        first = created.json()
        assert first["status"] == "QUEUED"
        assert client.get(path, headers=requester).status_code == 404
        first_url = f"/api/v1/evaluation-runs/{first['id']}"
        graph = build_graph(FixtureMatcher())
        assert process_one(app.state.engine, graph)
        assert not process_one(app.state.engine, graph)
        frozen = client.get(first_url).json()
        assert frozen["status"] == "COMPLETED"
        assert len(frozen["result"]["candidates"]) == 4
        for row in frozen["result"]["candidates"]:
            assert row["eligibility"] == "PENDING_REVIEW"
            assert row["score"] is None
            assert len(row["findings"][0]["suggested_evidence_ids"]) == 1
        assert client.get(path).json()[0]["candidate_count"] == 4

        hard_item, optional_item = (row["id"] for row in requirement["items"])

        def review_for(supplier, item, verdict, evidence_supplier=None):
            return {
                "quotation_version_id": candidates[supplier], "requirement_item_id": item,
                "verdict": verdict, "note": "人工复核演示证据",
                "evidence_ids": [str(evidence_ids[evidence_supplier or supplier])],
            }

        invalid = client.post(f"{first_url}/reviews", json={"findings": [review_for("A", hard_item, "PASS", "D")]})
        assert invalid.status_code == 422
        missing_evidence = {**review_for("A", hard_item, "PASS"), "evidence_ids": []}
        assert client.post(f"{first_url}/reviews", json={"findings": [missing_evidence]}).status_code == 422

        reviewed = client.post(f"{first_url}/reviews", json={"findings": [
            review_for("A", hard_item, "PASS"), review_for("A", optional_item, "PASS"),
            review_for("C", hard_item, "FAIL"),
            review_for("D", hard_item, "PASS"), review_for("D", optional_item, "FAIL"),
        ]})
        assert reviewed.status_code == 202
        next_run = reviewed.json()
        assert next_run["parent_run_id"] == first["id"]
        assert next_run["snapshot_hash"] != first["snapshot_hash"]
        assert process_one(app.state.engine, graph)
        result = client.get(f"/api/v1/evaluation-runs/{next_run['id']}").json()["result"]
        rows = {row["quotation_version_id"]: row for row in result["candidates"]}
        assert rows[candidates["A"]]["score"] == "89.00"
        assert rows[candidates["A"]]["components"] == {"price": "90.00", "delivery": "80.00", "technical": "100.00"}
        assert rows[candidates["B"]]["eligibility"] == "PENDING_REVIEW"
        assert rows[candidates["C"]]["eligibility"] == "INELIGIBLE"
        assert rows[candidates["B"]]["score"] is rows[candidates["C"]]["score"] is None
        assert result["baselines"] == {"price": "900.00", "delivery": 8}
        assert client.get(first_url).json()["result"] == frozen["result"]
