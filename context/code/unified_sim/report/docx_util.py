"""Small python-docx helpers shared by make_case_docs.py and make_summary_doc.py."""
from __future__ import annotations

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor


def new_document(landscape: bool = False, base_pt: float = 9.5) -> Document:
    doc = Document()
    st = doc.styles["Normal"]
    st.font.name = "Calibri"
    st.font.size = Pt(base_pt)
    st.element.rPr.rFonts.set(qn("w:eastAsia"), "Calibri")
    for s in ("Heading 1", "Heading 2", "Heading 3"):
        doc.styles[s].font.name = "Calibri"
        doc.styles[s].font.color.rgb = RGBColor(0x1F, 0x2A, 0x44)
    sec = doc.sections[0]
    if landscape:
        sec.orientation = WD_ORIENT.LANDSCAPE
        sec.page_width, sec.page_height = sec.page_height, sec.page_width
    for side in ("left_margin", "right_margin"):
        setattr(sec, side, Cm(1.8))
    sec.top_margin = Cm(1.6)
    sec.bottom_margin = Cm(1.6)
    return doc


def shade(cell, hex_fill: str):
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hex_fill.lstrip("#"))
    tcPr.append(shd)


def set_cell(cell, text, bold=False, size=None, color=None, italic=False):
    cell.text = ""
    p = cell.paragraphs[0]
    p.paragraph_format.space_after = Pt(0)
    p.paragraph_format.space_before = Pt(0)
    run = p.add_run("" if text is None else str(text))
    run.bold = bold
    run.italic = italic
    if size:
        run.font.size = Pt(size)
    if color:
        run.font.color.rgb = RGBColor.from_string(color.lstrip("#"))
    return run


def table(doc, header, rows, widths_cm=None, size=8, header_fill="1F2A44", zebra=True, bold_first_col=False):
    """Add a table; rows is a list of lists (cell values or (value, dict(bold=, fill=, color=)))."""
    t = doc.add_table(rows=1, cols=len(header))
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    hdr = t.rows[0].cells
    for i, h in enumerate(header):
        set_cell(hdr[i], h, bold=True, size=size, color="FFFFFF")
        shade(hdr[i], header_fill)
    for ri, r in enumerate(rows):
        cells = t.add_row().cells
        for i, v in enumerate(r):
            opts = {}
            if isinstance(v, tuple):
                v, opts = v
            set_cell(cells[i], v, bold=opts.get("bold", bold_first_col and i == 0), size=size,
                     color=opts.get("color"), italic=opts.get("italic", False))
            if opts.get("fill"):
                shade(cells[i], opts["fill"])
            elif zebra and ri % 2 == 1:
                shade(cells[i], "F3F3F1")
    if widths_cm:
        for row in t.rows:
            for i, w in enumerate(widths_cm):
                row.cells[i].width = Cm(w)
    return t


def kv_table(doc, pairs, widths_cm=(4.2, 13.0), size=8.5):
    t = doc.add_table(rows=0, cols=2)
    t.style = "Table Grid"
    for k, v in pairs:
        cells = t.add_row().cells
        set_cell(cells[0], k, bold=True, size=size)
        shade(cells[0], "EEF2F8")
        set_cell(cells[1], v, size=size)
    for row in t.rows:
        row.cells[0].width = Cm(widths_cm[0])
        row.cells[1].width = Cm(widths_cm[1])
    return t


def para(doc, text, bold=False, italic=False, size=None, color=None, style=None, space_after=4):
    p = doc.add_paragraph(style=style)
    r = p.add_run(text)
    r.bold = bold
    r.italic = italic
    if size:
        r.font.size = Pt(size)
    if color:
        r.font.color.rgb = RGBColor.from_string(color.lstrip("#"))
    p.paragraph_format.space_after = Pt(space_after)
    return p


def bullet(doc, text, bold_prefix: str | None = None):
    p = doc.add_paragraph(style="List Bullet")
    if bold_prefix:
        p.add_run(bold_prefix).bold = True
    p.add_run(text)
    p.paragraph_format.space_after = Pt(1)
    return p


def add_toc(doc, levels="1-2"):
    """Insert a Word TOC field (Word fills it on open / F9)."""
    p = doc.add_paragraph()
    run = p.add_run()
    fld = OxmlElement("w:fldSimple")
    fld.set(qn("w:instr"), f'TOC \\o "{levels}" \\h \\z \\u')
    r = OxmlElement("w:r")
    t = OxmlElement("w:t")
    t.text = "Table of contents: right-click and choose Update Field (or press F9)."
    r.append(t)
    fld.append(r)
    run._r.addnext(fld)
    return p


def update_fields_with_word(paths) -> list:
    """Open each .docx in Microsoft Word (COM, Windows only), update all fields (the TOC) and
    save.  Returns the list of files that could not be updated (e.g. Word not installed)."""
    import os
    failed = []
    try:
        import win32com.client  # type: ignore
        w = win32com.client.DispatchEx("Word.Application")
    except Exception:
        return [str(p) for p in paths]
    try:
        w.Visible = False
        w.DisplayAlerts = 0
        for p in paths:
            try:
                d = w.Documents.Open(os.path.abspath(str(p)), AddToRecentFiles=False)
                for toc in d.TablesOfContents:
                    toc.Update()
                d.Save()
                d.Close(False)
            except Exception:
                failed.append(str(p))
    finally:
        w.Quit()
    return failed
