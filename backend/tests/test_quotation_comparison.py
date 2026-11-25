from io import BytesIO

from fastapi.testclient import TestClient
from openpyxl import Workbook

from app.modules.documents.worker import process_one
from test_completion_features import instance


def make_quote_file(title, count, specification="工业版", unit="台", price=365):
    workbook = Workbook()
    for row in [
        ("报价总额", 1500), ("交期（天）", 8), ("税口径", "含税"),
        ("品名", "规格型号", "数量", "单位", "单价（人民币）"),
        (title, specification, count, unit, price),
    ]:
        workbook.active.append(row)
    stream = BytesIO()
    workbook.save(stream)
    workbook.close()
    return stream.getvalue()


def test_item_comparison_and_confirmed_quotation_preserve_source(instance):
    with TestClient(instance, headers={"Authorization": "Bearer buyer"}) as client:
        def post(path, body=None, **options):
            return client.post("/api/v1" + path, json=body, **options).raise_for_status().json()

        def get(path, **options):
            return client.get("/api/v1" + path, **options).raise_for_status().json()

        project = post("/projects", {"name": "采购比价", "category": "设备"})
        another = post("/projects", {"name": "其他采购", "category": "设备"})
        root = "/projects/" + project["id"]
        demand = post(root + "/requirement-versions", {"due_date": "2028-04-01", "items": [
            {"title": "打印机", "specification": "工业版", "quantity": 2, "unit": "台"},
            {"title": "备件", "specification": "通用", "quantity": 1, "unit": "件"},
        ]})
        post("/requirement-versions/" + demand["id"] + "/publish")

        def quote(base, name):
            return post(base + "/quotations", {"supplier_name": name,
                        "version": {"amount": "100", "delivery_days": 2, "tax_included": True}})

        a = quote(root, "供应商甲")["versions"][0]
        b = quote(root, "供应商乙")["versions"][0]
        unrelated = quote("/projects/" + another["id"], "供应商丙")["versions"][0]

        def upload(version, data, purpose):
            document = post("/quotation-versions/" + version["id"] + "/attachments?purpose=" + purpose,
                            files={"file": ("quote.xlsx", data)})
            assert process_one(instance.state.engine, instance.state.storage, None)
            return document

        doc = upload(a, make_quote_file("打印机", 2), "QUOTATION")
        upload(b, make_quote_file("打印机", 1, price=380), "QUOTATION")
        upload(b, make_quote_file("备件", 1, specification="通用", unit="件"), "CONTRACT")
        path = root + "/quotation-comparison"
        compared = get(path, params=[("version_ids", row["id"]) for row in (a, b)])
        equipment, spare = compared["rows"]
        assert [row["status"] for row in equipment["quotes"]] == ["MATCHED", "SHORT"]
        assert equipment["quotes"][1]["quantity_difference"] == "-1.000"
        assert equipment["price_spread"] is None
        assert [row["status"] for row in spare["quotes"]] == ["MISSING", "MISSING"]
        b_quote = next(row for row in get(root)["quotations"] if row["supplier_name"] == "供应商乙")
        updated_b = post("/quotations/" + b_quote["id"] + "/versions", {"amount": 110, "delivery_days": 3, "tax_included": True})
        upload(updated_b, make_quote_file("打印机", 2, price=380), "QUOTATION")
        comparable = get(path, params=[("version_ids", row["id"]) for row in (a, updated_b)])
        assert comparable["rows"][0]["price_spread"] == "15.00"
        invalid = client.get("/api/v1" + path, params=[("version_ids", row["id"]) for row in (a, unrelated)])
        assert invalid.status_code == 404

        confirmed_path = "/attachments/" + doc["id"] + "/confirm-quotation"
        idempotency = {"Idempotency-Key": "quote-verified"}
        updated = post(confirmed_path, {}, headers=idempotency)
        assert updated["version"] == 2 and updated["amount"] == "1500.00"
        assert post(confirmed_path, {}, headers=idempotency) == updated
        assert client.post("/api/v1" + confirmed_path, json={}).status_code == 409
        copy = get("/quotation-versions/" + updated["id"] + "/attachments")[0]
        old = get("/quotation-versions/" + a["id"] + "/attachments")[0]
        assert copy["id"] != old["id"] and copy["evidence"][0]["id"] != old["evidence"][0]["id"]
        assert copy["purpose"] == "QUOTATION"
        line = next(field for field in copy["fields"] if field["key"] == "quote_lines")["rows"][0]
        preview = get("/evidence/" + line["evidence_id"] + "/preview", params={"attachment_id": copy["id"]})
        assert preview["cell"] == "A5"
