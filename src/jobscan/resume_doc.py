"""Render a resume (base or tailored) to Word in a one-page layout, and to PDF with LibreOffice."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt

FONT = "Calibri"
BODY_PT = 9.5


def _bottom_border(paragraph) -> None:
    p_pr = paragraph._p.get_or_add_pPr()
    borders = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    for k, v in {"w:val": "single", "w:sz": "6", "w:space": "1", "w:color": "000000"}.items():
        bottom.set(qn(k), v)
    borders.append(bottom)
    p_pr.append(borders)


def _para(doc, text="", bold=False, italic=False, size=BODY_PT, align=None, space_after=0):
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(space_after)
    p.paragraph_format.space_before = Pt(0)
    if align:
        p.alignment = align
    if text:
        r = p.add_run(text)
        r.bold, r.italic, r.font.size = bold, italic, Pt(size)
    return p


def _left_right(doc, left, right, bold=False, italic=False, width_in=7.5):
    p = _para(doc)
    p.paragraph_format.tab_stops.add_tab_stop(Inches(width_in), WD_TAB_ALIGNMENT.RIGHT)
    r = p.add_run(left)
    r.bold, r.italic, r.font.size = bold, italic, Pt(BODY_PT)
    r2 = p.add_run("\t" + right)
    r2.bold, r2.italic, r2.font.size = bold, italic, Pt(BODY_PT)
    return p


def _heading(doc, text):
    p = _para(doc, text.upper(), bold=True, size=10.5)
    p.paragraph_format.space_before = Pt(4)
    _bottom_border(p)


def _bullet(doc, text):
    p = doc.add_paragraph(style="List Bullet")
    p.paragraph_format.space_after = Pt(0)
    p.paragraph_format.left_indent = Inches(0.2)
    # Bold the "Label:" lead-in, as in the original resume.
    if ":" in text[:60]:
        label, rest = text.split(":", 1)
        r = p.add_run(label + ":")
        r.bold = True
        r.font.size = Pt(BODY_PT)
        r2 = p.add_run(rest)
        r2.font.size = Pt(BODY_PT)
    else:
        p.add_run(text).font.size = Pt(BODY_PT)


def render_docx(resume: dict, out: Path) -> Path:
    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Inches(8.5), Inches(11)
    sec.left_margin = sec.right_margin = Inches(0.5)
    sec.top_margin = sec.bottom_margin = Inches(0.45)
    style = doc.styles["Normal"]
    style.font.name = FONT
    style.font.size = Pt(BODY_PT)
    style.element.rPr.rFonts.set(qn("w:eastAsia"), FONT)
    for name in ("Normal", "List Bullet"):
        pf = doc.styles[name].paragraph_format
        pf.line_spacing = 1.0
        pf.space_after = Pt(0)
        pf.space_before = Pt(0)

    _para(doc, resume["name"], bold=True, size=15, align=WD_ALIGN_PARAGRAPH.CENTER)
    _para(doc, resume["contact"], align=WD_ALIGN_PARAGRAPH.CENTER, space_after=2)

    _heading(doc, "Summary")
    _para(doc, " ".join(resume["summary"].split()))

    _heading(doc, "Technical Skills")
    for cat, val in resume["skills"].items():
        p = _para(doc)
        r = p.add_run(f"{cat}: ")
        r.bold, r.font.size = True, Pt(BODY_PT)
        p.add_run(val).font.size = Pt(BODY_PT)

    _heading(doc, "Professional Experience")
    for role in resume["experience"]:
        _left_right(doc, role["company"], role["location"], bold=True)
        _left_right(doc, role["title"], role["dates"], italic=True)
        for b in role["bullets"]:
            _bullet(doc, b)

    _heading(doc, "Education")
    for ed in resume["education"]:
        _left_right(doc, ed["school"], ed["location"], bold=True)
        _left_right(doc, ed["degree"], ed["dates"], italic=True)

    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(out)
    return out


def to_pdf(docx_path: Path) -> Path | None:
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        return None
    subprocess.run(
        [soffice, "--headless", "--convert-to", "pdf", "--outdir", str(docx_path.parent), str(docx_path)],
        check=True,
        capture_output=True,
        timeout=180,
    )
    pdf = docx_path.with_suffix(".pdf")
    return pdf if pdf.exists() else None


def pdf_pages(pdf: Path) -> int | None:
    try:
        from pypdf import PdfReader
    except ImportError:
        return None
    return len(PdfReader(str(pdf)).pages)
