from io import BytesIO
import re
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from openpyxl import load_workbook
from openpyxl.utils.cell import coordinate_to_tuple, get_column_letter
from pypdf import PdfWriter
from pypdf.annotations import Highlight
from pypdf.generic import ArrayObject, FloatObject

from app.core.security import User
from app.infra.database import DB
from app.modules.documents.parsers import PDF, XLSX
from app.modules.documents.router import attachment_for, original_data


router = APIRouter(prefix="/api/v1", tags=["证据定位"])


def authorized_evidence(db, actor, attachment_id, evidence_id):
    attachment, job = attachment_for(db, actor, attachment_id)
    span = next((span for span in job.evidence or [] if span["id"] == str(evidence_id)), None)
    if span is None:
        raise HTTPException(404, "找不到该附件中的证据")
    return attachment, span


@router.get("/evidence/{evidence_id}")
def evidence(evidence_id: UUID, attachment_id: UUID, db: DB, actor: User):
    attachment, span = authorized_evidence(db, actor, attachment_id, evidence_id)
    return {**span, "attachment_id": attachment.id, "filename": attachment.name, "media_type": attachment.media_type}


def highlight_pdf(content, span):
    writer = PdfWriter(clone_from=BytesIO(content))
    number = span["page"] - 1
    if not 0 <= number < len(writer.pages):
        raise ValueError("证据页码已超出原件页数")
    page = writer.pages[number]
    page.transfer_rotation_to_content()
    crop = page.cropbox
    xmin, top, xmax, bottom = span["bbox"]
    left = float(crop.left) + float(crop.width) * xmin / 1000
    right = float(crop.left) + float(crop.width) * xmax / 1000
    upper = float(crop.top) - float(crop.height) * top / 1000
    lower = float(crop.top) - float(crop.height) * bottom / 1000
    box = (left, lower, right, upper)
    points = [left, upper, right, upper, left, lower, right, lower]
    writer.add_annotation(number, Highlight(rect=box, quad_points=ArrayObject([FloatObject(value) for value in points])))
    with BytesIO() as out:
        writer.write(out)
        return out.getvalue()


def spreadsheet_slice(content, span):
    sheet_name = span.get("sheet")
    cell = span.get("cell")
    if not sheet_name or not cell or not re.fullmatch(r"[A-Z]{1,3}[1-9]\d{0,6}", cell):
        raise ValueError("缺少表格定位")
    selected_row, selected_col = coordinate_to_tuple(cell)
    first_row, first_col = max(1, selected_row - 4), max(1, selected_col - 2)
    workbook = load_workbook(BytesIO(content), read_only=True, data_only=False, keep_links=False)
    try:
        sheet = workbook[sheet_name]
        last_row = max(selected_row, min(sheet.max_row or selected_row, selected_row + 10))
        last_col = max(selected_col, min(sheet.max_column or selected_col, selected_col + 6))
        table_rows = [
            {"number": index, "values": [str(value)[:800] if value is not None else "" for value in values]}
            for index, values in enumerate(sheet.iter_rows(min_row=first_row, max_row=last_row, min_col=first_col,
                                                          max_col=last_col, values_only=True), start=first_row)
        ]
        return {"sheet": sheet_name, "cell": cell, "row": selected_row, "column": selected_col - first_col,
                "columns": [get_column_letter(index) for index in range(first_col, last_col + 1)], "rows": table_rows}
    finally:
        workbook.close()


@router.get("/evidence/{evidence_id}/preview")
def preview(evidence_id: UUID, attachment_id: UUID, request: Request, db: DB, actor: User):
    attachment, span = authorized_evidence(db, actor, attachment_id, evidence_id)
    return render_preview(request.app.state.storage, attachment, span)


def render_preview(storage, attachment, span):
    content = original_data(storage, attachment)
    try:
        if attachment.media_type == XLSX:
            return JSONResponse({"filename": attachment.name, **spreadsheet_slice(content, span)},
                                headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})
        if attachment.media_type == PDF and span.get("page"):
            data = highlight_pdf(content, span) if span.get("bbox") else content
            return Response(data, media_type=PDF, headers={"Cache-Control": "private, no-store",
                                                            "X-Content-Type-Options": "nosniff"})
    except Exception as exc:
        raise HTTPException(422, "无法生成该证据预览，可查看原文件") from exc
    raise HTTPException(422, "该证据暂无可用的预览定位")
