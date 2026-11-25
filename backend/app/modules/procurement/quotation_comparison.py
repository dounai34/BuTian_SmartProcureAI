from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from typing import Annotated
from unicodedata import normalize
from uuid import UUID, uuid5

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import ValidationError
from sqlalchemy import select

from app.core.security import User
from app.infra.database import DB
from app.infra.idempotency import once
from app.modules.accounts.project_roles import require_project_role
from app.modules.audit.events import record_event
from app.modules.documents.materials import lock_materials, wake_returned_workflow
from app.modules.documents.models import Attachment, ParseJob
from app.modules.documents.router import attachment_for, original_data
from app.modules.evaluation.rules import REVIEWABLE_DOCUMENT_STATES
from app.modules.procurement.models import Quotation, QuotationVersion, RequirementVersion
from app.modules.procurement.repository import ProcurementRepository
from app.modules.procurement.schemas import QuotationVersionCreate, QuotationVersionView


router = APIRouter(prefix="/api/v1", tags=["报价明细比较"])
FIELDS = ("amount", "delivery_days", "tax_basis")


def normalized(text):
    return " ".join(normalize("NFKC", text or "").casefold().split())


def quote_rows(db, identifiers):
    result = defaultdict(list)
    for attachment, job in db.execute(select(Attachment, ParseJob).join(ParseJob).where(
        Attachment.quotation_version_id.in_(identifiers), Attachment.trashed_at.is_(None),
        Attachment.purpose.is_distinct_from("CONTRACT"), ParseJob.status.in_(REVIEWABLE_DOCUMENT_STATES),
    ).order_by(Attachment.created_at, Attachment.id)):
        for field in job.fields or []:
            if field["key"] != "quote_lines":
                continue
            result[attachment.quotation_version_id].extend(
                {**line, "attachment_id": str(attachment.id), "filename": attachment.name,
                 "media_type": attachment.media_type} for line in field.get("rows", [])
            )
    return result


def align(items, lines):
    matches = []
    by_title = defaultdict(list)
    for line in lines:
        if title := normalized(line.get("title")):
            by_title[title].append(line)
    counts = defaultdict(int)
    for item in items:
        counts[normalized(item.title)] += 1

    for item in items:
        key = normalized(item.title)
        candidates = by_title[key]
        exact = [line for line in candidates if normalized(line.get("specification")) == normalized(item.specification)]
        if exact:
            selected = exact
        else:
            selected = candidates if counts[key] == 1 else []
        matches.append(selected)

    claims = defaultdict(int)
    for selected in matches:
        if len(selected) == 1:
            claims[selected[0]["evidence_id"]] += 1
    used = set()
    aligned = []
    for item, selected in zip(items, matches):
        if not selected:
            key = normalized(item.title)
            status = "AMBIGUOUS" if by_title[key] else "MISSING" if lines else "NO_DETAIL"
            aligned.append({"status": status, "line": None})
            continue
        if len(selected) > 1 or claims[selected[0]["evidence_id"]] > 1:
            aligned.append({"status": "AMBIGUOUS", "line": None})
            continue
        line = selected[0]
        used.add(line["evidence_id"])
        difference = None
        if not line.get("unit") or not line.get("quantity"):
            status = "UNKNOWN"
        elif normalized(line["unit"]) != normalized(item.unit):
            status = "UNIT_MISMATCH"
        else:
            difference = Decimal(line["quantity"]) - item.quantity
            status = "SHORT" if difference < 0 else "MATCHED"
        aligned.append({"status": status, "line": line, "quantity_difference": str(difference) if difference is not None else None,
                        "specification_matches": normalized(line.get("specification")) == normalized(item.specification)})
    return aligned, [line for line in lines if line["evidence_id"] not in used]


@router.get("/projects/{project_id}/quotation-comparison")
def compare(project_id: UUID, db: DB, actor: User, version_ids: Annotated[list[UUID], Query(min_length=2, max_length=8)]):
    require_project_role(db, actor, project_id, "buyer", "requester", "approver", "auditor")
    if len(set(version_ids)) != len(version_ids):
        raise HTTPException(422, "请选择不同的报价版本")
    requirement = db.scalar(select(RequirementVersion).where(
        RequirementVersion.project_id == project_id, RequirementVersion.published_at.is_not(None),
    ).order_by(RequirementVersion.version.desc()).limit(1))
    if requirement is None:
        raise HTTPException(409, "请先发布采购需求，再按需求项比价")
    records = {version.id: (version, name) for version, name in db.execute(
        select(QuotationVersion, Quotation.supplier_name).join(Quotation)
        .where(Quotation.project_id == project_id, QuotationVersion.id.in_(version_ids))
    )}
    if set(records) != set(version_ids):
        raise HTTPException(404, "存在不属于当前项目的报价版本")
    details = quote_rows(db, version_ids)
    columns, aligned = [], []
    for identifier in version_ids:
        version, name = records[identifier]
        matches, unmatched = align(requirement.items, details[identifier])
        aligned.append(matches)
        columns.append({"id": identifier, "supplier": name, "version": version.version,
                        "amount": str(version.amount), "tax_included": version.tax_included, "unmatched": unmatched})
    same_tax = len({column["tax_included"] for column in columns}) == 1
    rows = []
    for index, item in enumerate(requirement.items):
        quotes = [matches[index] for matches in aligned]
        comparable = all(cell["status"] == "MATCHED" and cell["specification_matches"]
                         and cell["line"].get("unit_price") is not None for cell in quotes)
        spread = None
        if same_tax and comparable:
            prices = [Decimal(cell["line"]["unit_price"]) for cell in quotes]
            spread = str(max(prices) - min(prices))
        rows.append({"id": item.id, "title": item.title, "specification": item.specification, "required": item.required,
                     "quantity": str(item.quantity), "unit": item.unit, "quotes": quotes, "price_spread": spread})
    return {"requirement_version": requirement.version, "columns": columns, "rows": rows, "same_tax": same_tax}


def adopt(db, actor, identifier, storage):
    attachment, _ = attachment_for(db, actor, identifier, buyer_only=True)
    current_id = attachment.quotation_version_id
    source = db.get(QuotationVersion, current_id)
    quote = ProcurementRepository(db).get_quotation_for_update(source.quotation_id, actor.name)
    if quote is None:
        raise HTTPException(404, "找不到报价")
    lock_materials(db, quote.project_id)
    require_project_role(db, actor, quote.project_id, "buyer")
    db.refresh(quote)
    if quote.voided_at is not None:
        raise HTTPException(409, "报价已作废，请登记新版后重新参与比价")
    attachment, job = attachment_for(db, actor, identifier, buyer_only=True)
    db.refresh(attachment)
    if quote.versions[-1].id != current_id:
        raise HTTPException(409, "报价已更新，请从最新报价版本确认提取结果")
    if attachment.trashed_at or attachment.purpose == "CONTRACT" or job.status not in REVIEWABLE_DOCUMENT_STATES:
        raise HTTPException(409, "请选择当前版本中已解析的报价附件")
    evidence_ids = {span["id"] for span in job.evidence or []}
    fields = {field["key"]: field for field in job.fields or [] if field["status"] == "EXTRACTED"
              and field["value"] is not None and field["evidence_ids"] and set(field["evidence_ids"]) <= evidence_ids}
    if not set(FIELDS) <= fields.keys() or fields["tax_basis"]["value"] not in {"含税", "未税"}:
        raise HTTPException(422, "总额、交期和税口径均须有明确的原文证据")
    try:
        draft = QuotationVersionCreate(amount=fields["amount"]["value"], delivery_days=fields["delivery_days"]["value"],
                                       tax_included=fields["tax_basis"]["value"] == "含税")
    except ValidationError as exc:
        raise HTTPException(422, "提取结果超出报价字段允许范围") from exc

    original_data(storage, attachment)
    version = QuotationVersion(quotation_id=quote.id, version=source.version + 1, created_by=actor.name,
                               **draft.model_dump())
    db.add(version)
    db.flush()
    copy = Attachment(quotation_version_id=version.id, name=attachment.name, media_type=attachment.media_type,
                      size=attachment.size, sha256=attachment.sha256, object_key=attachment.object_key,
                      storage_backend=attachment.storage_backend, purpose="QUOTATION")
    db.add(copy)
    db.flush()
    identifiers = {old: str(uuid5(copy.id, old)) for old in evidence_ids}
    parsed_fields = []
    for field in job.fields:
        entry = {**field, "evidence_ids": [identifiers[old] for old in field["evidence_ids"]]}
        if "rows" in field:
            entry["rows"] = [{**row, "evidence_id": identifiers[row["evidence_id"]]} for row in field["rows"]]
        parsed_fields.append(entry)
    now = datetime.now(timezone.utc)
    db.add(ParseJob(attachment_id=copy.id, status=job.status, next_run_at=now, deadline=now,
                    evidence=[{**span, "id": identifiers[span["id"]]} for span in job.evidence], fields=parsed_fields))
    record_event(db, actor, "QUOTATION_EXTRACTION_CONFIRMED", version.id, project_id=quote.project_id,
                 detail={"source_attachment_id": str(attachment.id), "source_sha256": attachment.sha256,
                         "new_attachment_id": str(copy.id), "source_version_id": str(current_id),
                         "fields": [fields[key] for key in FIELDS]})
    wake_returned_workflow(db, quote.project_id)
    db.commit()
    return QuotationVersionView.model_validate(version)


@router.post("/attachments/{attachment_id}/confirm-quotation", response_model=QuotationVersionView, status_code=201)
def confirm(attachment_id: UUID, request: Request, db: DB, actor: User):
    attachment_for(db, actor, attachment_id, buyer_only=True)
    return once(db, actor, request, {}, lambda tx: adopt(tx, actor, attachment_id, request.app.state.storage))
