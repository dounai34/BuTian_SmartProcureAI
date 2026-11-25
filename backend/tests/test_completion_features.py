import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import UUID

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.infra.database import make_engine
from app.infra.object_store import OSS_PREFIX, ObjectStorage
from app.main import create_app
from app.modules.compliance.import_models import PolicyImport
from app.modules.compliance.import_worker import process_import
from app.modules.evaluation.checkpoint_run import resume_evaluation
from app.modules.operations.models import IdempotentWrite
from app.modules.procurement.models import Project, RequirementImport
from app.modules.procurement.requirement_imports import PREFIX as REQUIREMENTS_PREFIX
from app.modules.evaluation.matcher import EvidenceMatcher
from app.modules.evaluation.worker import process_resumable
from app.modules.approval.checkpoints import approval_checkpointer


@pytest.fixture
def instance(tmp_path, monkeypatch, request):
    variable = {"postgresql": "SMARTPROCURE_COMPLETION_TEST_DATABASE_URL",
                "workflow-postgresql": "SMARTPROCURE_WORKFLOW_TEST_DATABASE_URL"}.get(getattr(request, "param", None))
    if variable:
        url = os.getenv(variable)
        if not url:
            pytest.skip("需要独立 PostgreSQL 测试库")
    else:
        url = "sqlite:///" + (tmp_path / "test.sqlite3").as_posix()
    monkeypatch.setenv("DATABASE_URL", url)
    command.upgrade(Config("alembic.ini"), "head")
    objects = {}
    monkeypatch.setattr(ObjectStorage, "put",
                        lambda self, key, content, media_type, *, prefix=OSS_PREFIX: objects.update({(prefix, key): content}))
    monkeypatch.setattr(ObjectStorage, "get", lambda self, key, *, prefix=OSS_PREFIX, backend="oss": objects[(prefix, key)])
    return create_app(Settings(url, "buyer", "requester"))


def test_qualification_history_and_document_integrity(instance):
    with TestClient(instance, headers={"Authorization":"Bearer buyer"}) as client:
        supplier = client.post("/api/v1/supplier-master", json={"name":"合成企业","credit_code":"0"*18}).json()
        path = "/api/v1/supplier-master/" + supplier["id"] + "/qualifications"
        row = client.post(path, json={"name":"资质 A", "certificate_number":"A-1","issuer":"合成机构","source":"原件第 1 页",
                                     "valid_from":"2026-01-01","valid_until":"2026-12-31"}).json()
        base = path + "/" + row["id"]
        pdf = b"%PDF-1.4 synthetic certificate"
        first = client.post(base+"/original", files={"file":("certificate.pdf",pdf)})
        assert first.status_code == 200, first.text
        original = first.json()["document_id"]
        assert client.post(base+"/original", files={"file":("certificate.pdf",pdf)}).json()["version"] == 2
        renewal = {"version":2,"reason":"续期核验","valid_from":"2026-01-01","valid_until":"2027-12-31"}
        response = client.post(base+"/renew", json=renewal, headers={"Idempotency-Key":"renew-A"})
        assert response.status_code == 200, response.text
        assert response.json()["needs_original"]
        assert client.post(base+"/renew", json=renewal, headers={"Idempotency-Key":"renew-A"}).json() == response.json()
        assert client.post(base+"/original", files={"file":("certificate.pdf",pdf)}).status_code == 409
        new = client.post(base+"/original", files={"file":("renewed.pdf",pdf+b" renewed")}).json()
        assert not new["needs_original"]
        revoked = client.post(base+"/revoke", json={"version":4,"reason":"资料失效"})
        assert revoked.status_code == 200 and revoked.json()["revoked_at"]
        history = client.get(base+"/history").json()
        assert [row["version"] for row in history] == [5,4,3,2]
        assert history[2]["before"]["document_id"] == original
        assert client.get(base+"/originals/"+original).content == pdf
        assert client.get(base+"/originals/"+original, headers={"Authorization":"Bearer requester"}).status_code == 403


def test_policy_import_claim_preserves_source_and_requires_review(instance):
    class Miner:
        def submit(self, identifier, raw):
            assert raw.startswith(b"%PDF-")
            return "synthetic-batch"
        def poll(self, provider, identifier):
            assert provider == "synthetic-batch"
            return ([{"page_idx":2,"text":"第一条 采购比价须保留报价原件。"}], b"synthetic-archive")

    with TestClient(instance, headers={"Authorization":"Bearer buyer"}) as client:
        imports = "/api/v1/organization/policy-imports"
        first = client.post(imports,files={"file":("policy.pdf",b"%PDF-1.4 synthetic policy")})
        assert first.status_code == 202, first.text
        row = first.json()
        assert process_import(instance.state.engine, instance.state.storage, Miner())
        with Session(instance.state.engine) as db:
            db.execute(update(PolicyImport).where(PolicyImport.id == UUID(row["id"]))
                       .values(next_run_at=datetime.now(timezone.utc)-timedelta(seconds=1)))
            db.commit()
        assert process_import(instance.state.engine, instance.state.storage, Miner())
        assert not process_import(instance.state.engine, instance.state.storage, Miner())
        detail = client.get(imports+"/"+row["id"]).json()
        assert detail["status"] == "READY"
        passage, = detail["excerpts"]
        policy = "/api/v1/organization/policy-versions"
        body = {"title":"合成制度","code":"IMPORT","source":"policy.pdf","effective_from":"2026-01-01",
                "import_id":row["id"],"clauses":[{"number":"第一条","title":"原件","text":passage["text"],"excerpt_ids":[passage["id"]]}]}
        draft = client.post(policy, json=body)
        assert draft.status_code == 201, draft.text
        assert draft.json()["clauses"][0]["source_refs"] == [{"id":passage["id"],"page":3}]
        publish = policy+"/"+draft.json()["id"]+"/publish"
        assert client.post(publish).status_code == 422
        assert client.post(publish, json={"confirmed":True}).status_code == 200
        assert client.get(imports+"/"+row["id"]+"/original").content.startswith(b"%PDF-")


def test_json_writes_are_idempotent_and_conflicts_do_not_add_rows(instance):
    headers = {"Authorization":"Bearer buyer","Idempotency-Key":"one-project"}
    with TestClient(instance) as client:
        def call(_):
            return client.post("/api/v1/projects", json={"name":"测试项目","category":"设备"}, headers=headers)

        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(call, range(2)))
        one, two = responses
        assert one.status_code == two.status_code == 201, (one.text, two.text)
        assert one.json() == two.json()
        assert client.post("/api/v1/projects", json={"name":"其他项目","category":"设备"}, headers=headers).status_code == 409
        with Session(instance.state.engine) as db:
            assert db.scalar(select(func.count()).select_from(Project)) == 1
            assert db.scalar(select(func.count()).select_from(IdempotentWrite)) == 1


def test_evaluation_checkpoint_replays_only_the_failed_candidate(tmp_path):
    from threading import Event
    from time import sleep

    a_done = Event()
    calls = []
    class Matcher:
        def suggest(self, profile, items, evidence):
            name = evidence[0]["name"]
            calls.append(name)
            if name == "A":
                a_done.set()
            elif calls.count("B") == 1:
                assert a_done.wait(4)
                sleep(0.12)
                raise RuntimeError("simulated failed node")
            return {"status":"DISABLED","suggestions":{}}

    snapshot = {"items":[{"id":"item","required":False}],"model":None,"weights":{"price":100,"delivery":0,"technical":0},
                "tax_included":True,"candidates":[{"quotation_version_id": name,"evidence":[{"name":name}],"reviews":[],
                                                  "amount":"1","tax_included":True,"delivery_days":1} for name in ("A","B")]}
    engine = make_engine("sqlite:///" + (tmp_path / "checkpoint.sqlite3").as_posix())
    matcher = Matcher()
    try:
        with pytest.raises(RuntimeError):
            resume_evaluation(engine, matcher, "test-run", snapshot)
        outcome = resume_evaluation(engine, matcher, "test-run", snapshot)
        assert len(outcome["candidates"]) == 2
        assert calls.count("A") == 1 and calls.count("B") == 2
        assert resume_evaluation(engine, matcher, "test-run", snapshot) == outcome
        assert len(calls) == 3
    finally:
        engine.dispose()


def test_requirement_import_draft_is_scoped_and_preserves_original_page(instance, monkeypatch):
    class Miner:
        def submit(self, identifier, content):
            assert content.startswith(b"%PDF-")
            return "batch"

        def poll(self, batch, identifier):
            return ([{"page_idx": 2, "text": "工作台\n数量：2 台\n约束：强制\n交付截止：2027年2月18日"}], b"zip")

    with TestClient(instance, headers={"Authorization": "Bearer buyer"}) as client:
        def project(name):
            return client.post("/api/v1/projects", json={"name": name, "category": "设备"}).json()["id"]

        base = "/api/v1/projects/" + project("需求书")
        other = "/api/v1/projects/" + project("另一项目")
        pdf = b"%PDF-1.4 synthetic requirement"
        response = client.post(base + "/requirement-imports", files={"file": ("requirements.pdf", pdf)})
        assert response.status_code == 202, response.text
        job_id = response.json()["id"]
        assert client.post(base + "/requirement-imports", files={"file": ("rename.pdf", pdf)}).json()["id"] == job_id
        assert client.get(other + "/requirement-imports/" + job_id + "/original").status_code == 404
        assert process_import(instance.state.engine, instance.state.storage, Miner(), model=RequirementImport, prefix=REQUIREMENTS_PREFIX)
        with Session(instance.state.engine) as db:
            db.execute(update(RequirementImport).where(RequirementImport.id == UUID(job_id))
                       .values(next_run_at=datetime.now(timezone.utc) - timedelta(seconds=1)))
            db.commit()
        assert process_import(instance.state.engine, instance.state.storage, Miner(), model=RequirementImport, prefix=REQUIREMENTS_PREFIX)
        detail = client.get(base + "/requirement-imports/" + job_id).json()
        assert detail["status"] == "READY"
        candidate, = detail["candidates"]
        assert (candidate["quantity"], candidate["unit"], candidate["required"]) == ("2", "台", True)
        assert detail["suggested_due_date"] == "2027-02-18"
        sent = []
        def fake_suggest(excerpts):
            sent.extend(excerpts)
            return [{"title":"工作台","excerpt_ids":[excerpts[0]["id"]],"pages":[3]}]
        monkeypatch.setattr("app.modules.procurement.requirement_imports.generate_suggestions", fake_suggest)
        endpoint = base + "/requirement-imports/" + job_id + "/suggest"
        valid = {"excerpt_ids":[candidate["id"]], "consent":True}
        assert client.post(endpoint, json={**valid, "consent":False}).status_code == 422
        assert client.post(endpoint, json={**valid, "excerpt_ids":["66bc8b0e-d2c9-420e-87d5-bb4f947463d2"]}).status_code == 422
        assert not sent
        assert client.post(endpoint, json=valid).json()["items"][0]["pages"] == [3]
        assert len(sent) == 1
        body = {"due_date": detail["suggested_due_date"], "source_import_id": job_id,
                "due_date_excerpt_id": detail["due_date_excerpt_id"], "items": [{
            **{key: candidate[key] for key in ("title", "specification", "quantity", "unit", "required")},
            "excerpt_ids": [candidate["id"]],
        }]}
        assert client.post(other + "/requirement-versions", json=body).status_code == 404
        created = client.post(base + "/requirement-versions", json=body)
        assert created.status_code == 201, created.text
        version = created.json()
        assert version["published_at"] is None
        assert version["due_date_source"]["page"] == 3
        assert version["items"][0]["source_refs"][0]["page"] == 3
        assert version["items"][0]["source_refs"][0]["filename"] == "requirements.pdf"
        assert client.get(base + "/requirement-imports/" + job_id + "/original").content == pdf
        original = "/api/v1/requirement-versions/" + version["id"]
        assert client.post(original + "/publish").status_code == 200
        clone = client.post(original + "/copy").raise_for_status().json()
        assert clone["due_date_source"] == version["due_date_source"]
        assert clone["items"][0]["source_refs"] == version["items"][0]["source_refs"]
        item = clone["items"][0]
        edit = {"draft_revision": clone["draft_revision"], "due_date": "2027-02-20", "items": [
            {key: item[key] for key in ("id", "title", "specification", "quantity", "unit", "required")},
        ]}
        url = "/api/v1/requirement-versions/" + clone["id"]
        revised = client.put(url, json=edit).raise_for_status().json()
        assert revised["due_date_source"] is None
        assert revised["items"][0]["source_refs"] == version["items"][0]["source_refs"]
        edit["draft_revision"] = revised["draft_revision"]
        edit["items"][0]["retain_sources"] = False
        detached = client.put(url, json=edit).raise_for_status().json()
        assert detached["items"][0]["source_refs"] is None
        project = client.get(base).raise_for_status().json()
        assert project["requirements"][1]["items"][0]["source_refs"] == version["items"][0]["source_refs"]
        assert project["requirements"][1]["due_date_source"] == version["due_date_source"]


@pytest.mark.parametrize("instance", ["sqlite", "postgresql"], indirect=True)
def test_hard_constraints_fulfillment_snapshots_and_project_gaps(instance):
    with TestClient(instance, headers={"Authorization": "Bearer buyer"}) as client:
        def post(path, body, status=201):
            result = client.post("/api/v1" + path, json=body)
            assert result.status_code == status, result.text
            return result.json()

        project = post("/projects", {"name": "合成采购", "category": "设备"})
        base = "/projects/" + project["id"]
        supplier = post("/supplier-master", {"name": "合成供应商", "credit_code": "0" * 18})
        lifecycle = "/supplier-master/" + supplier["id"] + "/fulfillment"
        history = {"kind": "DELIVERY_LATE", "occurred_on": "2025-01-15", "reference": "合成合同 A",
                   "source": "收货单第 1 页", "notes": "延期 2 天"}
        registered = post(lifecycle, history)
        req = post(base + "/requirement-versions", {
            "due_date": "2027-02-18", "constraints": {"max_budget": "1000.00", "max_delivery_days": 10, "tax_included": True},
            "items": [{"title": "颜色", "specification": "可选", "required": False, "quantity": 1, "unit": "件"}],
        })
        post("/requirement-versions/" + req["id"] + "/publish", None, status=200)
        for title, amount, days, tax, supplier_id in [
            ("合成供应商", "1000.00", 10, True, supplier["id"]),
            ("价格超标", "1000.01", 10, True, None),
            ("交期超标", "100.00", 11, True, None),
            ("税口径不同", "100.00", 8, False, None),
        ]:
            post(base + "/quotations", {"supplier_name": title, "supplier_id": supplier_id,
                                       "version": {"amount": amount, "delivery_days": days, "tax_included": tax}})
        run = post(base + "/evaluation-runs", {"weights": {"price": 100, "delivery": 0, "technical": 0}}, status=202)
        with approval_checkpointer(instance.state.engine, setup=True):
            pass
        assert process_resumable(instance.state.engine, EvidenceMatcher())
        run_path = "/api/v1/evaluation-runs/" + run["id"]
        detail = client.get(run_path).json()
        versions = {row["quotation_version_id"]: row for row in detail["snapshot"]["candidates"]}
        outcomes = {versions[row["quotation_version_id"]]["supplier_name"]: row for row in detail["result"]["candidates"]}
        assert outcomes["合成供应商"]["rank"] == 1
        assert outcomes["价格超标"]["eligibility"] == outcomes["交期超标"]["eligibility"] == "INELIGIBLE"
        assert outcomes["税口径不同"]["eligibility"] == "PENDING_REVIEW"
        assert all(outcomes[name]["rank"] is None for name in ("价格超标", "交期超标", "税口径不同"))
        source = versions[outcomes["合成供应商"]["quotation_version_id"]]
        assert source["fulfillment"] == [registered]
        post(lifecycle, {**history, "kind": "ACCEPTANCE_PASSED", "reference": "合成合同 B"})
        assert client.get(run_path).json()["snapshot"]["candidates"] == detail["snapshot"]["candidates"]

        gaps = client.get("/api/v1" + base + "/gaps").json()["items"]
        assert any(row["stage"] == "attachments" and row["supplier"] == "合成供应商" for row in gaps)
        assert any(row["title"] == "预算上限" and row["status"] == "BLOCKED" for row in gaps)
        assert any(row["title"] == "交期上限" and row["status"] == "BLOCKED" for row in gaps)
        assert any(row["supplier"] == "税口径不同" and "税口径" in row["detail"] for row in gaps)
        assert client.get("/api/v1" + base + "/gaps", headers={"Authorization": "Bearer requester"}).status_code == 404
        assert client.get("/api/v1" + lifecycle, headers={"Authorization": "Bearer requester"}).status_code == 403
