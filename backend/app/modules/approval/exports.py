from html import escape
from io import BytesIO
import os
from pathlib import Path
from threading import Lock

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Inches, Mm, Pt, RGBColor
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import CondPageBreak, LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle

from app.modules.approval.report import ELIGIBILITY, FULFILLMENT_LABELS, VERDICTS


MEDIA_TYPES = {"html": "text/html", "pdf": "application/pdf",
               "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
               "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
FONT = "SmartProcureCJK"
COLUMN_FRACTIONS = {2: (0.26, 0.74), 3: (0.26, 0.15, 0.59),
                    4: (0.19, 0.15, 0.29, 0.37), 7: (0.23, 0.14, 0.12, 0.10, 0.15, 0.14, 0.12)}
_font_lock = Lock()


def location(row):
    if row.get("page"):
        return f"{row['filename']} 第 {row['page']} 页"
    return f"{row['filename']} {row.get('sheet', '')}!{row.get('cell', '')}"


def citation(row):
    return f"{location(row)}\n{row['text']}" if row.get('text') else location(row)


def parts(task, decision, report, reviewers=()):
    snapshot = task.snapshot
    evaluation = snapshot["evaluation"]
    selected = snapshot["selected"]
    approvals = [(decision.actor, "已批准", decision.decided_at.isoformat(), decision.reason)]
    if reviewers:
        approvals = [(row["actor"], f"第 {row['step']} 级批准", row["decided_at"].isoformat(), row["reason"])
                     for row in reviewers if row["outcome"] == "APPROVE"]
    yield "报告摘要", ("项目", "内容"), [
        ("采购项目", snapshot["project_name"]), ("采购品类", snapshot["category"]),
        ("推荐供应商", f"{selected['supplier_name']} · 报价 V{selected['version']}"),
        ("送审说明", snapshot["reason"]), ("需求版本", f"V{evaluation['requirement_version']}"),
        ("交付截止", evaluation["due_date"]), ("评估规则", evaluation["rule_version"]),
        ("评分权重", "、".join(f"{label} {evaluation['weights'].get(key, 0)}%"
                               for key, label in (("price", "价格"), ("delivery", "交期"), ("technical", "需求匹配")))),
        ("审批任务", str(task.id)), ("冻结快照 SHA-256", task.snapshot_hash),
        ("源报告 SHA-256", report.content_hash),
    ]
    yield "审批结论", ("操作人", "结论", "时间", "说明"), approvals
    yield "供应商排名", ("供应商", "报价", "税口径", "交期", "准入", "总分", "排名"), [
        (row["supplier_name"], row["amount"], "含税" if row["tax_included"] else "未税", row["delivery_days"],
         ELIGIBILITY[row["eligibility"]], row.get("score"), row.get("rank")) for row in snapshot["standings"]
    ]
    yield "需求核验", ("需求", "结论", "依据与说明"), [
        (row["title"], VERDICTS[row["verdict"]],
         "\n".join([row.get("note") or "", *(citation(span) for span in row["evidence"]),
                    *(f"{ref['filename']} 第 {ref['page']} 页" for ref in row.get("source_refs", []))]).strip())
        for row in selected["requirements"]
    ]
    yield "合规核验", ("检查项", "结论", "制度与合同依据"), [
        (f"{row['number']} {row['title']}", VERDICTS[row["verdict"]],
         "\n".join([f"{row['policy_title']} V{row['policy_version']} · {row['source']}",
                    *(citation(span) for span in row["evidence"]), row.get("note") or ""]).strip())
        for row in selected["risks"]
    ]
    if selected.get("fulfillment"):
        yield "履约证据", ("日期", "记录类型", "合同编号", "证据来源"), [
            (row["occurred_on"], FULFILLMENT_LABELS[row["kind"]], row["reference"], row["source"])
            for row in selected["fulfillment"]
        ]


def as_text(value):
    return "—" if value is None or value == "" else str(value)


def ensure_pdf_font():
    configured = os.getenv("SMARTPROCURE_PDF_FONT_PATH", "").strip()
    windows = Path(os.getenv("WINDIR", "C:/Windows")) / "Fonts"
    candidates = [Path(configured)] if configured else [
        Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"), windows / "msyh.ttc", windows / "simsun.ttc",
    ]
    with _font_lock:
        if FONT in pdfmetrics.getRegisteredFontNames():
            return
        for path in candidates:
            if path.is_file():
                pdfmetrics.registerFont(TTFont(FONT, str(path)))
                return
        raise FileNotFoundError("缺少用于报告的中文 TrueType 字体")


def pdf_export(sections):
    ensure_pdf_font()
    stream = BytesIO()
    doc = SimpleDocTemplate(stream, pagesize=A4, leftMargin=44, rightMargin=44,
                            topMargin=46, bottomMargin=42, title="采购比选报告", invariant=1)
    title = ParagraphStyle("Title", fontName=FONT, fontSize=23, leading=30, spaceAfter=14, textColor=colors.HexColor("#173e32"))
    heading = ParagraphStyle("Heading", parent=title, fontSize=14, leading=19, spaceBefore=13, spaceAfter=7)
    cell = ParagraphStyle("Cell", fontName=FONT, fontSize=9, leading=13, wordWrap="CJK")

    def paragraph(value):
        return Paragraph(escape(as_text(value)).replace("\n", "<br/>"), cell)

    story = [Paragraph("采购比选报告", title)]
    for label, headers, rows in sections:
        story.extend([CondPageBreak(86), Paragraph(label, heading)])
        table = LongTable([[paragraph(v) for v in row] for row in [headers, *rows]],
                          colWidths=[doc.width * f for f in COLUMN_FRACTIONS[len(headers)]],
                          repeatRows=1, splitInRow=1, hAlign="LEFT")
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eaf2ec")),
            ("LINEBELOW", (0, 0), (-1, 0), 0.4, colors.HexColor("#9cb8a8")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("LINEBELOW", (0, 1), (-1, -1), 0.25, colors.HexColor("#dde6df")),
        ]))
        story.extend([table, Spacer(1, 4)])

    def page_number(canvas, _):
        canvas.setFillColor(colors.HexColor("#50665c"))
        canvas.setFont(FONT, 9)
        canvas.drawRightString(551, 25, f"第 {canvas.getPageNumber()} 页")

    doc.build(story, onFirstPage=page_number, onLaterPages=page_number)
    return stream.getvalue()


def docx_export(sections):
    document = Document()
    document.core_properties.title = "采购比选报告"
    document.core_properties.subject = "经人工审批的供应商比选记录"
    normal = document.styles["Normal"]
    normal.font.name, normal.font.size = "Calibri", Pt(10.5)
    normal.element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "宋体")
    section = document.sections[0]
    section.page_width, section.page_height = Mm(210), Mm(297)
    section.left_margin = section.right_margin = Inches(0.7)
    section.top_margin = section.bottom_margin = Inches(0.72)
    width = section.page_width - section.left_margin - section.right_margin
    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    footer.add_run("第 ")
    page_field = OxmlElement("w:fldSimple")
    page_field.set(qn("w:instr"), "PAGE")
    footer._p.append(page_field)
    footer.add_run(" 页")

    document.add_paragraph("采购比选报告", style="Title")
    for label, headers, rows in sections:
        document.add_heading(label, level=1)
        table = document.add_table(rows=0, cols=len(headers), style="Table Grid")
        table.autofit = False
        widths = [int(width * fraction) for fraction in COLUMN_FRACTIONS[len(headers)]]
        for column, column_width in zip(table.columns, widths):
            column.width = column_width
        for index, values in enumerate([headers, *rows]):
            row = table.add_row()
            if index == 0:
                row._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
            if max(len(as_text(value)) for value in values) <= 450:
                row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
            for cell, value, column_width in zip(row.cells, values, widths):
                cell.width = column_width
                run = cell.paragraphs[0].add_run(as_text(value))
                run.bold = index == 0
                run.font.color.rgb = RGBColor.from_string("20342B")
                if index == 0:
                    shading = OxmlElement("w:shd")
                    shading.set(qn("w:fill"), "EAF2EC")
                    cell._tc.get_or_add_tcPr().append(shading)
    stream = BytesIO()
    document.save(stream)
    return stream.getvalue()


def xlsx_export(sections):
    workbook = Workbook()
    for index, (label, headers, rows) in enumerate(sections):
        sheet = workbook.active if index == 0 else workbook.create_sheet()
        sheet.title = label
        for row_index, row in enumerate([headers, *rows], start=1):
            for column, value in enumerate(row, start=1):
                target = sheet.cell(row_index, column, as_text(value))
                target.data_type = "s"
                target.alignment = Alignment(wrap_text=True, vertical="top")
                if row_index == 1:
                    target.font = Font(bold=True, color="FFFFFF")
                    target.fill = PatternFill("solid", fgColor="225943")
            lines = max(len(as_text(value)) // 30 + as_text(value).count("\n") + 1 for value in row)
            sheet.row_dimensions[row_index].height = min(140, max(20, 14 * lines))
        for column in range(1, len(headers) + 1):
            sheet.column_dimensions[get_column_letter(column)].width = 18 if column < len(headers) else 58
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
    stream = BytesIO()
    workbook.save(stream)
    workbook.close()
    return stream.getvalue()


EXPORTERS = {"pdf": pdf_export, "docx": docx_export, "xlsx": xlsx_export}
