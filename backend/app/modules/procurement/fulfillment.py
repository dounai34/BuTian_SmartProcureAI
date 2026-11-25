from datetime import date
from decimal import Decimal
from collections import Counter
import csv
from hashlib import sha256
from io import StringIO
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import StringConstraints, ValidationError
from sqlalchemy import extract, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.common.schemas import Contract
from app.core.security import Buyer
from app.infra.database import DB
from app.infra.evidence_files import download_pdf, pdf_upload, store_pdf
from app.infra.idempotency import once
from app.modules.audit.events import record_event
from app.modules.documents.upload import QuotationUpload
from app.modules.procurement.supplier_master import supplier_for
from app.modules.procurement.supplier_models import Supplier, SupplierFulfillment


router = APIRouter(prefix="/api/v1/supplier-master/{supplier_id}/fulfillment", tags=["供应商履约"])
PREFIX = "smartprocure/fulfillment/"
CSV_FIELDS = ('kind', 'occurred_on', 'reference', 'source', 'notes')
Kind = Literal["DELIVERY_ON_TIME", "DELIVERY_LATE", "ACCEPTANCE_PASSED", "ACCEPTANCE_FAILED", "BREACH"]


class FulfillmentCreate(Contract):
    kind: Kind
    occurred_on: date
    reference: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    source: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
    notes: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""


def fulfillment_view(row):
    return {"id": str(row.id), "kind": row.kind, "occurred_on": row.occurred_on.isoformat(),
            "reference": row.reference, "source": row.source, "notes": row.notes, "recorded_by": row.recorded_by,
            "document": {"filename": row.document_filename, "sha256": row.document_sha256}
            if row.document_key else None}


@router.get("")
def list_fulfillment(supplier_id: UUID, db: DB, actor: Buyer):
    supplier_for(db, actor, supplier_id)
    rows = db.scalars(select(SupplierFulfillment).where(SupplierFulfillment.supplier_id == supplier_id)
                      .order_by(SupplierFulfillment.occurred_on.desc(), SupplierFulfillment.id.desc()).limit(100))
    return [fulfillment_view(row) for row in rows]


@router.get("/summary")
def summary(supplier_id: UUID, db: DB, actor: Buyer, from_on: date, to_on: date,
            late_threshold: Decimal | None = None, acceptance_threshold: Decimal | None = None):
    supplier_for(db, actor, supplier_id)
    if not 0 <= (to_on - from_on).days <= 3660:
        raise HTTPException(422, "请选择不超过十年的有效统计区间")
    for value in (late_threshold, acceptance_threshold):
        if value is not None and (not value.is_finite() or not 0 <= value <= 100):
            raise HTTPException(422, "阈值须为 0 到 100 之间的百分比")
    occurred = SupplierFulfillment.occurred_on
    year, month = extract("year", occurred), extract("month", occurred)
    result = db.execute(select(year, month, SupplierFulfillment.kind, func.count()).where(
        SupplierFulfillment.supplier_id == supplier_id, occurred.between(from_on, to_on)
    ).group_by(year, month, SupplierFulfillment.kind).order_by(year, month))
    months = {}
    for yyyy, mm, kind, count in result:
        months.setdefault(f"{int(yyyy):04}-{int(mm):02}", Counter())[kind] = count
    total = Counter()
    for group in months.values():
        total.update(group)
    metrics = metrics_from_counts(total)
    checks = []
    for key, threshold, numerator, denominator, upper_bound in (
        ("late_rate", late_threshold, "late", "delivery_total", True),
        ("acceptance_rate", acceptance_threshold, "accepted", "acceptance_total", False),
    ):
        if threshold is None:
            continue
        total = metrics[denominator]
        direction = 1 if upper_bound else -1
        exceeded = direction * (100 * metrics[numerator] - threshold * total) > 0
        checks.append({"kind": key, "threshold": threshold, "actual": metrics[key],
                       "verdict": "UNKNOWN" if not total else "FAIL" if exceeded else "PASS"})
    return {"from_on": from_on, "to_on": to_on, "metrics": metrics, "checks": checks,
            "trend": [{"month": label, **metrics_from_counts(counts)} for label, counts in months.items()]}


@router.post("/import")
def csv_import(supplier_id: UUID, file: QuotationUpload, db: DB, actor: Buyer):
    supplier_for(db, actor, supplier_id)
    content = file.file.read(256 * 1024 + 1)
    if not content or len(content) > 256 * 1024:
        raise HTTPException(422, "请上传 256 KB 以内的 UTF-8 CSV")
    try:
        reader = csv.DictReader(StringIO(content.decode("utf-8-sig"), newline=""), strict=True)
        if tuple(reader.fieldnames or []) != CSV_FIELDS:
            raise HTTPException(422, "CSV 列应为 kind,occurred_on,reference,source,notes")
        records = []
        today = date.today()
        for line in reader:
            if len(records) >= 500:
                raise HTTPException(422, "每次最多导入 500 条")
            try:
                if set(line) != set(CSV_FIELDS) or None in line.values():
                    raise ValueError("列数有误")
                body = FulfillmentCreate.model_validate(line)
                if body.occurred_on > today:
                    raise ValueError("日期超过今天")
            except (ValidationError, ValueError) as exc:
                raise HTTPException(422, f"CSV 第 {reader.line_num} 行字段、日期或代码无效") from exc
            records.append(body)
    except (UnicodeDecodeError, csv.Error) as exc:
        raise HTTPException(422, "CSV 编码或格式无效，请使用 UTF-8 CSV") from exc
    if not records:
        raise HTTPException(422, "CSV 未包含数据")

    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    added = 0
    for body in records:
        digest = sha256(body.model_dump_json().encode()).hexdigest()
        result = db.scalar(insert(SupplierFulfillment).values(
            supplier_id=supplier_id, recorded_by=actor.name, import_key=digest, **body.model_dump(),
        ).on_conflict_do_nothing(index_elements=["supplier_id", "import_key"]).returning(SupplierFulfillment.id))
        added += result is not None
    if added:
        record_event(db, actor, "SUPPLIER_FULFILLMENT_IMPORTED", supplier_id,
                     detail={"added": added, "skipped": len(records) - added})
    db.commit()
    return {"added": added, "skipped": len(records) - added}


@router.post("", status_code=201)
def register_fulfillment(supplier_id: UUID, body: FulfillmentCreate, request: Request, db: DB, actor: Buyer):
    supplier_for(db, actor, supplier_id)
    if body.occurred_on > date.today():
        raise HTTPException(422, "履约日期不能晚于今天")

    def save(tx):
        row = SupplierFulfillment(supplier_id=supplier_id, recorded_by=actor.name, **body.model_dump())
        tx.add(row)
        tx.flush()
        record_event(tx, actor, "SUPPLIER_FULFILLMENT_RECORDED", row.id,
                     detail={"supplier_id": str(supplier_id), "kind": row.kind})
        tx.commit()
        return fulfillment_view(row)

    return once(db, actor, request, body, save)


def fulfillment_record(db, actor, supplier_id, record_id):
    supplier_for(db, actor, supplier_id)
    row = db.get(SupplierFulfillment, record_id)
    if row is None or row.supplier_id != supplier_id:
        raise HTTPException(404, "找不到该供应商的履约记录")
    return row


@router.post("/{record_id}/original")
def add_original(supplier_id: UUID, record_id: UUID, request: Request, file: QuotationUpload, db: DB, actor: Buyer):
    row = fulfillment_record(db, actor, supplier_id, record_id)
    filename, data, digest = pdf_upload(file)
    if row.document_sha256 == digest:
        return fulfillment_view(row)
    if row.document_key:
        raise HTTPException(409, "该记录已归档原件，补充材料请登记新记录")
    key = f"{actor.organization_id}/{row.id}/{digest}.pdf"
    store_pdf(request.app.state.storage, PREFIX, key, data)
    changed = db.scalar(update(SupplierFulfillment).where(
        SupplierFulfillment.id == record_id, SupplierFulfillment.document_key.is_(None)
    ).values(document_key=key, document_sha256=digest, document_filename=filename).returning(SupplierFulfillment.id))
    db.refresh(row)
    if not changed and row.document_sha256 != digest:
        raise HTTPException(409, "该记录已归档其他原件，请刷新")
    if changed:
        record_event(db, actor, "SUPPLIER_FULFILLMENT_EVIDENCE", row.id, detail={"supplier_id": str(supplier_id)})
        db.commit()
    return fulfillment_view(row)


@router.get("/{record_id}/original")
def get_original(supplier_id: UUID, record_id: UUID, request: Request, db: DB, actor: Buyer):
    return download_fulfillment(request.app.state.storage, fulfillment_record(db, actor, supplier_id, record_id))


def download_fulfillment(storage, row, *, digest=None):
    if row is None or not row.document_key or (digest is not None and row.document_sha256 != digest):
        raise HTTPException(404, "找不到已引用的履约原件")
    return download_pdf(storage, PREFIX, row.document_key, row.document_sha256, row.document_filename)


def metrics_from_counts(counts):
    late = counts["DELIVERY_LATE"]
    deliveries = late + counts["DELIVERY_ON_TIME"]
    accepted = counts["ACCEPTANCE_PASSED"]
    inspections = accepted + counts["ACCEPTANCE_FAILED"]

    def percentage(count, total):
        return format(Decimal(100 * count) / total, ".2f") if total else None

    return {"sample_size": sum(counts.values()), "delivery_total": deliveries, "late": late,
            "late_rate": percentage(late, deliveries), "acceptance_total": inspections, "accepted": accepted,
            "acceptance_rate": percentage(accepted, inspections), "breaches": counts["BREACH"]}


def performance_metrics(records):
    counts = Counter(row["kind"] for row in records)
    risks = [
        {"kind": kind, "record_ids": [row["id"] for row in records if row["kind"] == kind]}
        for kind in ("BREACH", "DELIVERY_LATE", "ACCEPTANCE_FAILED") if counts[kind]
    ]
    return {**metrics_from_counts(counts), "risks": risks}


def snapshot_fulfillment(db, organization_id, supplier_ids, as_of):
    if not supplier_ids:
        return {}
    ranks = select(
        SupplierFulfillment.id,
        func.row_number().over(partition_by=SupplierFulfillment.supplier_id,
                               order_by=(SupplierFulfillment.occurred_on.desc(), SupplierFulfillment.id.desc())).label("rank"),
    ).join(Supplier).where(Supplier.organization_id == organization_id,
                           SupplierFulfillment.supplier_id.in_(supplier_ids),
                           SupplierFulfillment.occurred_on <= as_of).subquery()
    rows = db.scalars(select(SupplierFulfillment).join(ranks, SupplierFulfillment.id == ranks.c.id)
                      .where(ranks.c.rank <= 20)
                      .order_by(SupplierFulfillment.supplier_id, ranks.c.rank))
    grouped = {}
    for row in rows:
        grouped.setdefault(row.supplier_id, []).append(fulfillment_view(row))
    return grouped
