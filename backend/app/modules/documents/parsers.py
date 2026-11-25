from decimal import Decimal, InvalidOperation
from io import BytesIO
import re
from unicodedata import normalize
from uuid import NAMESPACE_URL, uuid5
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook


MAX_UPLOAD = 10 * 1024 * 1024
PDF = "application/pdf"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

LABELS = {
    "报价总额": ("amount", "报价总额"),
    "交期（天）": ("delivery_days", "交期（天）"),
    "税口径": ("tax_basis", "税口径"),
}


class ParseError(ValueError):
    pass


def inspect_upload(name: str, content: bytes) -> str:
    if name.lower().endswith(".pdf") and content.startswith(b"%PDF-"):
        return PDF
    if name.lower().endswith(".xlsx"):
        try:
            with ZipFile(BytesIO(content)) as package:
                entries = package.infolist()
                names = package.namelist()
                if (
                    len(entries) <= 1000
                    and sum(entry.file_size for entry in entries) <= 30 * 1024 * 1024
                    and "xl/workbook.xml" in names
                    and "[Content_Types].xml" in names
                    and not any("vbaproject" in name.lower() or name.startswith("xl/externalLinks/") for name in names)
                ):
                    return XLSX
        except (BadZipFile, OSError, ValueError) as exc:
            raise ParseError("XLSX 文件损坏或无法读取") from exc
    raise ParseError("请上传有效的 PDF 或不含宏和外部链接的 XLSX 文件")


def evidence_id(attachment_id, locator: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"smartprocure:{attachment_id}:{locator}"))


def normalize_field(field: str, value) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if field == "tax_basis":
        text = str(value).strip()
        return text if text in {"含税", "未税"} else None
    try:
        number = Decimal(str(value))
        if not number.is_finite() or number < 0:
            return None
        if field == "delivery_days":
            return str(int(number)) if number <= 3650 and number == number.to_integral_value() else None
        return f"{number:.2f}" if number < 10**14 and number == number.quantize(Decimal("0.01")) else None
    except (InvalidOperation, ValueError):
        return None


LINE_HEADER = ("品名", "规格型号", "数量", "单位", "单价(人民币)")


def line_text(cell, limit):
    if cell.data_type == "f" or cell.value is None:
        return None
    return str(cell.value).strip()[:limit] or None


def quantity_text(cell):
    text = line_text(cell, 30)
    if not text or not re.fullmatch(r"[0-9]{1,11}(?:\.[0-9]{1,3})?", text) or Decimal(text) <= 0:
        return None
    return text


def quote_lines(attachment_id, sheet):
    if sheet.sheet_state != "visible" or (sheet.max_column or 0) < len(LINE_HEADER):
        return []
    lines = []
    header = False
    for index, row in enumerate(sheet.iter_rows(min_col=1, max_col=len(LINE_HEADER)), start=1):
        cells = tuple(normalize("NFKC", str(cell.value)).strip() if cell.value is not None else "" for cell in row)
        if cells == LINE_HEADER:
            header = True
            continue
        if not header:
            continue
        if not any(cells) or any(cells[0] == label for label in ("合计", "总计", *LABELS)):
            header = False
            continue
        if len(lines) == 100:
            raise ParseError("单张报价明细超过 100 行，请拆分后上传")
        key = f"A{index}"
        evidence = {"id": evidence_id(attachment_id, f"{sheet.title}!{key}"), "sheet": sheet.title,
                    "cell": key, "text": " | ".join(value[:120] for value in cells)}
        data = {"title": line_text(row[0], 120), "specification": line_text(row[1], 500),
                "quantity": quantity_text(row[2]), "unit": line_text(row[3], 24),
                "unit_price": normalize_field("amount", row[4].value) if row[4].data_type != "f" else None,
                "sheet": sheet.title, "cell": key, "evidence_id": evidence["id"]}
        lines.append((evidence, data))
    return lines


def parse_xlsx(attachment_id, raw: bytes):
    with BytesIO(raw) as stream:
        workbook = load_workbook(stream, data_only=False, read_only=True, keep_links=False)
        try:
            if len(workbook.worksheets) > 20:
                raise ParseError("工作表超过 20 张，无法自动复核")
            candidates = {key: [] for key, _ in LABELS.values()}
            evidence = []
            for sheet in workbook.worksheets:
                if sheet.max_row is None or sheet.max_column is None or sheet.max_row > 2000 or sheet.max_column > 40:
                    raise ParseError("单张表的范围超出 2000 行、40 列")
                for row_index, row in enumerate(sheet.iter_rows(min_col=1, max_col=2), start=1):
                    label, cell = row
                    if not isinstance(label.value, str) or label.value.strip() not in LABELS:
                        continue
                    field, _ = LABELS[label.value.strip()]
                    coordinate = f"B{row_index}"
                    locator = f"{sheet.title}!{coordinate}"
                    value = normalize_field(field, cell.value) if sheet.sheet_state == "visible" and cell.data_type != "f" else None
                    row_evidence = {
                        "id": evidence_id(attachment_id, locator),
                        "sheet": sheet.title,
                        "cell": coordinate,
                        "text": str(cell.value)[:500] if cell.value is not None else "空单元格",
                    }
                    if len(evidence) >= 150:
                        raise ParseError("候选字段过多，请按报价模板整理文件")
                    evidence.append(row_evidence)
                    candidates[field].append((value, row_evidence["id"]))
            details = [pair for sheet in workbook.worksheets for pair in quote_lines(attachment_id, sheet)]
            if len(evidence) + len(details) > 150:
                raise ParseError("报价证据超过 150 条，请拆分后上传")
            fields = []
            for field, label in LABELS.values():
                matches = candidates[field]
                value = matches[0][0] if len(matches) == 1 else None
                fields.append({
                    "key": field, "label": label, "value": value,
                    "status": "EXTRACTED" if value is not None else "UNKNOWN",
                    "evidence_ids": [item[1] for item in matches],
                })
            if details:
                evidence.extend(span for span, _ in details)
                rows = [row for _, row in details]
                complete = all(all(row[field] is not None for field in ('title', 'specification', 'quantity', 'unit', 'unit_price')) for row in rows)
                fields.append({"key": "quote_lines", "label": "报价明细", "value": str(len(rows)) + " 行",
                               "status": "EXTRACTED" if complete else "UNKNOWN", "rows": rows,
                               "evidence_ids": [row['evidence_id'] for row in rows]})
            return evidence, fields
        finally:
            workbook.close()


def parse_mineru(attachment_id, payload: list[dict]):
    evidence = []
    for index, block in enumerate(payload):
        if not isinstance(block, dict):
            continue
        page = block.get("page_idx")
        snippets = [block.get(name) for name in ("text", "table_caption", "table_body")]
        text = " ".join(
            snippet if isinstance(snippet, str) else " ".join(map(str, snippet))
            for snippet in snippets if isinstance(snippet, (str, list))
        ).strip()
        if type(page) is not int or page < 0 or not text:
            continue
        span = {"id": evidence_id(attachment_id, f"page:{page + 1}:block:{index}"),
                "page": page + 1, "text": text[:2000]}
        bounds = block.get("bbox")
        if (isinstance(bounds, list) and len(bounds) == 4
                and all(type(value) in (int, float) and 0 <= value <= 1000 for value in bounds)
                and bounds[0] < bounds[2] and bounds[1] < bounds[3]):
            span["bbox"] = bounds
        evidence.append(span)
        if len(evidence) == 150:
            break
    patterns = {
        "amount": r"报价总额\s*[:：]\s*(?:人民币|[¥￥])\s*((?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:[.][0-9]{1,2})?)(?:\s*元)?",
        "delivery_days": r"交期\s*[:：]\s*([0-9]+)\s*天",
        "tax_basis": r"税口径\s*[:：]\s*(含税|未税)",
    }
    fields = []
    for field, label in LABELS.values():
        matches = []
        for block in evidence:
            for line in block["text"].splitlines():
                match = re.fullmatch(patterns[field], line.strip())
                if match:
                    value = normalize_field(field, match.group(1).replace(",", ""))
                    matches.append((block["id"], value))
        value = matches[0][1] if len(matches) == 1 else None
        fields.append({
            "key": field, "label": label, "value": value,
            "status": "EXTRACTED" if value is not None else "UNKNOWN",
            "evidence_ids": list(dict.fromkeys(item[0] for item in matches)),
        })
    return evidence, fields
