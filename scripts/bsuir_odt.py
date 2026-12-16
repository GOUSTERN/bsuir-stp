"""BSUIR STP 01-2024 .odt builder (native ODF, no Word).

  init CONFIG.json OUT.odt   - styled document + title page (+ abstract, contents)
  add  DOC.odt CHUNK.md      - append markup chunk (see SKILL.md)
  fix  DOC.odt [--pdf]       - lint, update contents via LibreOffice, optional PDF
  build CONFIG.json OUT.odt CHUNK.md... [--pdf] - init + add all chunks + fix
  preview DOC.odt|PDF OUTDIR [1,2,8] - contact sheet(s) or listed pages

Requires: odfpy, pillow; LibreOffice (soffice) for fix/preview; poppler-utils for preview.
"""
import contextlib, io, json, os, re, struct, subprocess, sys, tempfile, zlib
from odf.opendocument import OpenDocumentText, load
from odf.style import (Style, DefaultStyle, TextProperties, ParagraphProperties, PageLayout,
                       PageLayoutProperties, MasterPage, Footer, Header, TabStop, TabStops,
                       TableProperties, TableColumnProperties, TableCellProperties,
                       TableRowProperties, ListLevelProperties, FooterStyle, HeaderStyle,
                       HeaderFooterProperties)
from odf.text import (P, Span, H, TableOfContent, OutlineStyle, OutlineLevelStyle,
                      TableOfContentSource, TableOfContentEntryTemplate, PageNumber,
                      Tab, LineBreak, IndexEntryChapter, IndexEntryText,
                      IndexEntryTabStop, IndexEntryPageNumber, IndexTitle)
from odf.table import Table, TableColumn, TableRow, TableCell, TableHeaderRows
from odf.draw import Frame, Image
from odf.teletype import extractText
from odf.dc import Title, Creator
from odf.element import Element
from odf.namespaces import STYLENS

FONT = "Times New Roman"
TEXT_W_CM = 16.5
HEADINGS = {"Heading1", "Heading1NoBreak", "Heading2", "Heading3", "StructHeading", "AppendixHeading"}
RE_IMG = re.compile(r"^!\[.*?\]\((.+?)\)(?:\{w=([\d.]+)\})?$")
RE_FORM = re.compile(r"^\$\$(.+?)\$\$\s*(\(.+?\))?$")
RE_BT_FORM = re.compile(r"^`(.+?)`\s*(\(.+?\))?$")
UNNUMBERED = {"введение", "заключение", "список использованных источников", "реферат"}
RE_ITEM = re.compile(r"^(\s*)(- |– |\d+\) |\d+ |[а-я]\) )")
RE_HNUM = re.compile(r"^\s*(\d+(?:\.\d+)*)\s+")
INLINE = re.compile(r"(\*\*.+?\*\*|\*.+?\*|_\{.+?\}|\^\{.+?\})")
FORMULA_INLINE = re.compile(r"(\*\*.+?\*\*|\*.+?\*|_\{.+?\}|\^\{.+?\}|_\(.+?\)|\^\(.+?\)|\^[A-Za-zА-Яа-я0-9]+|_[A-Za-zА-Яа-я0-9]+)")


# ---------------------------------------------------------------- styles

def save(doc, path):
    try:
        doc.save(path)
    except PermissionError:
        sys.exit(f"error: {path} is locked (open in LibreOffice?). Close it or build to another path.")


def _pstyle(doc, name, parent="Normal", text=None, para=None, tabs=(), masterpage=None):
    kw = {"name": name, "family": "paragraph", "parentstylename": parent}
    if masterpage:
        kw["masterpagename"] = masterpage
    s = Style(**kw)
    if text:
        s.addElement(TextProperties(**text))
    pp = ParagraphProperties(**para) if para else ParagraphProperties()
    if tabs:
        ts = TabStops()
        for pos, kind in tabs:
            ts.addElement(TabStop(position=pos, type=kind))
        pp.addElement(ts)
    s.addElement(pp)
    doc.styles.addElement(s)
    return s


def _cstyle(doc, name, **props):
    s = Style(name=name, family="text")
    s.addElement(TextProperties(**props))
    doc.styles.addElement(s)
    return s


def setup_styles(doc, new_page_sections=True, toc_page_start=None):
    ds = DefaultStyle(family="paragraph")
    ds.addElement(TextProperties(fontname=FONT, fontsize="14pt", language="ru-RU", country="RU"))
    ds.addElement(ParagraphProperties(textalign="justify", textindent="1.25cm", lineheight="100%",
                                      margintop="0cm", marginbottom="0cm"))
    doc.styles.addElement(ds)

    _pstyle(doc, "Normal", text={"fontname": FONT, "fontsize": "14pt", "language": "ru-RU", "country": "RU"},
            para={"textalign": "justify", "textindent": "1.25cm", "lineheight": "100%",
                  "margintop": "0cm", "marginbottom": "0cm"})
    # Заголовки выравниваются по первой строке обычного абзаца (отступ ровно 1.25 см).
    # Отрицательный margin компенсирует внутренний сдвиг заголовков LibreOffice.
    head_para = {"textalign": "left", "textindent": "1.25cm", "marginleft": "-0.88cm",
                 "margintop": "0cm", "marginbottom": "0cm", "keepwithnext": "always"}
    _pstyle(doc, "Heading1", text={"fontname": FONT, "fontsize": "14pt", "fontweight": "bold",
                                   "texttransform": "uppercase"},
            para=dict(head_para, **{"breakbefore": "page" if new_page_sections else "auto"}),
            masterpage="Standard")
    _pstyle(doc, "Heading1NoBreak", text={"fontname": FONT, "fontsize": "14pt", "fontweight": "bold",
                                          "texttransform": "uppercase"},
            para=dict(head_para, **{"breakbefore": "auto"}))
    for lvl in (2, 3):
        _pstyle(doc, f"Heading{lvl}", text={"fontname": FONT, "fontsize": "14pt", "fontweight": "bold"},
                para=dict(head_para))
    _pstyle(doc, "StructHeading", "Heading1",
            para={"textalign": "center", "textindent": "0cm", "marginleft": "0cm", "margintop": "0cm",
                  "marginbottom": "0cm", "breakbefore": "page"},
            masterpage="Standard")
    _pstyle(doc, "PlainHeading", text={"fontname": FONT, "fontsize": "14pt", "fontweight": "bold",
                                       "texttransform": "uppercase"},
            para={"textalign": "center", "textindent": "0cm", "marginbottom": "0cm",
                  "keepwithnext": "always"})
    toc_para = {"textalign": "center", "textindent": "0cm", "marginbottom": "0cm",
                "keepwithnext": "always", "breakbefore": "page"}
    if toc_page_start is not None:
        toc_para["pagenumber"] = str(toc_page_start)
    _pstyle(doc, "TocHeading", "PlainHeading",
            para=toc_para,
            masterpage="Standard")
    _pstyle(doc, "NoNumberHeading", "PlainHeading",
            para={"textalign": "center", "textindent": "0cm", "marginbottom": "0cm",
                  "keepwithnext": "always", "breakbefore": "page"},
            masterpage="NoNumber")
    _pstyle(doc, "NoNumberPage", para={"textindent": "0cm", "breakbefore": "page"},
            masterpage="NoNumber")
    _pstyle(doc, "AppendixHeading", "Heading1",
            text={"texttransform": "none"},
            para={"textalign": "center", "textindent": "0cm", "marginleft": "0cm", "margintop": "0cm",
                  "marginbottom": "0cm", "breakbefore": "page"},
            masterpage="Appendix")
    _pstyle(doc, "Figure", para={"textalign": "center", "textindent": "0cm", "margintop": "0cm",
                                 "marginbottom": "0cm", "lineheight": "100%", "keepwithnext": "always"})
    _pstyle(doc, "FigureGap", para={"textalign": "left", "textindent": "0cm", "margintop": "0cm",
                                    "marginbottom": "0cm", "lineheight": "100%", "keepwithnext": "always"})
    _pstyle(doc, "FigureCaption", para={"textalign": "center", "textindent": "0cm",
                                        "marginbottom": "0cm"})
    _pstyle(doc, "TableCaption", para={"textalign": "left", "textindent": "0cm", "margintop": "0cm",
                                       "keepwithnext": "always"})
    _pstyle(doc, "TableText", text={"fontname": FONT, "fontsize": "14pt"},
            para={"textalign": "left", "textindent": "0cm", "lineheight": "100%"})
    _pstyle(doc, "Formula", para={"textindent": "0cm", "margintop": "0cm", "marginbottom": "0cm"},
            tabs=(("8.25cm", "center"), ("16.5cm", "right")))
    _pstyle(doc, "Where", para={"textalign": "justify", "textindent": "1.25cm",
                                "lineheight": "100%", "margintop": "0cm", "marginbottom": "0cm"})
    _pstyle(doc, "WhereCont", para={"textalign": "justify", "textindent": "0cm",
                                    "lineheight": "100%", "margintop": "0cm", "marginbottom": "0cm"})
    _pstyle(doc, "ListPara", para={"textalign": "justify", "textindent": "-0.6cm", "marginleft": "1.85cm"})
    _pstyle(doc, "Sublist", para={"textalign": "justify", "textindent": "-0.6cm", "marginleft": "3.1cm"})
    _pstyle(doc, "Code", text={"fontfamily": "Courier New", "fontsize": "12pt"},
            para={"textalign": "left", "textindent": "0cm", "lineheight": "100%"})
    _pstyle(doc, "AppendixHeader", para={"textalign": "right", "textindent": "0cm", "marginbottom": "0cm"})
    _pstyle(doc, "AppendixEnd", para={"textalign": "right", "textindent": "0cm", "margintop": "0cm"})
    _pstyle(doc, "PageBreak", para={"breakbefore": "page"})
    _pstyle(doc, "Footer", text={"fontname": FONT, "fontsize": "14pt"},
            para={"textalign": "right", "textindent": "0cm"})
    _pstyle(doc, "TitleFirst", para={"textindent": "0cm", "lineheight": "100%"},
            masterpage="First")
    _pstyle(doc, "TitleCenter", text={"fontname": FONT, "fontsize": "14pt"},
            para={"textalign": "center", "textindent": "0cm", "lineheight": "100%"})
    _pstyle(doc, "TitleLeft", text={"fontname": FONT, "fontsize": "14pt"},
            para={"textalign": "left", "textindent": "0cm", "lineheight": "100%"},
            tabs=(("10cm", "left"),))
    _pstyle(doc, "TitleBig", text={"fontname": FONT, "fontsize": "16pt", "fontweight": "bold"},
            para={"textalign": "center", "textindent": "0cm", "lineheight": "100%"})
    _pstyle(doc, "TitleGap", para={"textindent": "0cm", "lineheight": "100%"})
    for lvl in (1, 2, 3):
        _pstyle(doc, f"Contents{lvl}", para={"textalign": "left", "textindent": "0cm",
                                             "marginleft": f"{(lvl - 1) * 0.5}cm",
                                             "lineheight": "100%"})

    outline = OutlineStyle(name="Outline")
    for lvl in (1, 2, 3):
        ols = OutlineLevelStyle(level=lvl, numformat="")
        # 0.88 cm + LibreOffice's default label gap = 1.25 cm heading indent
        ols.addElement(ListLevelProperties(spacebefore="0.88cm", minlabelwidth="0cm"))
        outline.addElement(ols)
    doc.styles.addElement(outline)

    _cstyle(doc, "Bold", fontweight="bold")
    _cstyle(doc, "Italic", fontstyle="italic")
    _cstyle(doc, "Sub", textposition="sub 58%")
    _cstyle(doc, "Sup", textposition="super 58%")

    pl = PageLayout(name="PageLayout")
    pl.addElement(PageLayoutProperties(pagewidth="21cm", pageheight="29.7cm",
                                       margintop="2cm", marginbottom="1cm",
                                       marginleft="3cm", marginright="1.5cm",
                                       writingmode="lr-tb"))
    hs = HeaderStyle()
    hs.addElement(HeaderFooterProperties(minheight="10mm"))
    pl.addElement(hs)
    fs = FooterStyle()
    fs.addElement(HeaderFooterProperties(minheight="10mm"))
    pl.addElement(fs)
    doc.automaticstyles.addElement(pl)

    mp = MasterPage(name="Standard", pagelayoutname="PageLayout")
    footer = Footer()
    fp = P(stylename="Footer")
    fp.addElement(PageNumber())
    footer.addElement(fp)
    mp.addElement(footer)
    doc.masterstyles.addElement(mp)
    doc.masterstyles.addElement(MasterPage(name="First", pagelayoutname="PageLayout"))
    doc.masterstyles.addElement(MasterPage(name="NoNumber", pagelayoutname="PageLayout"))
    amp = MasterPage(name="Appendix", pagelayoutname="PageLayout")
    header = Header()
    hp = P(stylename="AppendixHeader")
    hp.addText("Продолжение приложения А")
    header.addElement(hp)
    amp.addElement(header)
    hf = Element(qname=(STYLENS, "header-first"))
    hf.addElement(P(stylename="AppendixHeader"))
    amp.childNodes.insert(1, hf)
    footer = Footer()
    fp = P(stylename="Footer")
    fp.addElement(PageNumber())
    footer.addElement(fp)
    amp.addElement(footer)
    doc.masterstyles.addElement(amp)


# ---------------------------------------------------------------- inline

def runs(p, text):
    text = text.replace(" - ", " – ").replace(" — ", " – ")
    for part in INLINE.split(text):
        if not part:
            continue
        if part.startswith("**"):
            p.addElement(Span(stylename="Bold", text=part[2:-2]))
        elif part.startswith("*"):
            p.addElement(Span(stylename="Italic", text=part[1:-1]))
        elif part.startswith("_{"):
            p.addElement(Span(stylename="Sub", text=part[2:-1]))
        elif part.startswith("^{"):
            p.addElement(Span(stylename="Sup", text=part[2:-1]))
        else:
            for i, chunk in enumerate(part.split("\t")):
                if i:
                    p.addElement(Tab())
                if chunk:
                    p.addText(chunk)
    return p


def formula_runs(p, text):
    text = text.replace(" - ", " – ").replace(" — ", " – ")
    for part in FORMULA_INLINE.split(text):
        if not part:
            continue
        if part.startswith("**"):
            p.addElement(Span(stylename="Bold", text=part[2:-2]))
        elif part.startswith("*"):
            p.addElement(Span(stylename="Italic", text=part[1:-1]))
        elif part.startswith("_{"):
            p.addElement(Span(stylename="Sub", text=part[2:-1]))
        elif part.startswith("^{"):
            p.addElement(Span(stylename="Sup", text=part[2:-1]))
        elif part.startswith("^("):
            p.addElement(Span(stylename="Sup", text=part[2:-1]))
        elif part.startswith("^"):
            p.addElement(Span(stylename="Sup", text=part[1:]))
        elif part.startswith("_("):
            p.addElement(Span(stylename="Sub", text=part[2:-1]))
        elif part.startswith("_"):
            p.addElement(Span(stylename="Sub", text=part[1:]))
        else:
            p.addText(part)
    return p


def para(doc, text="", style="Normal", raw=False):
    p = P(stylename=style)
    if raw:
        text = text.replace("\t", "    ")
        n = len(text) - len(text.lstrip(" "))
        p.addText("\u00A0" * n + text[n:])
    else:
        runs(p, text)
    doc.text.addElement(p)
    return p


def _plain(doc, text="", style="TitleCenter"):
    return para(doc, text, style)


# ---------------------------------------------------------------- title page

TITLES = {
    "lab": "**ОТЧЕТ**\nпо лабораторной работе № {number}\nпо дисциплине «{discipline}»\nна тему\n«{topic}»",
    "course": "**ПОЯСНИТЕЛЬНАЯ ЗАПИСКА**\n{WORK}\nна тему\n**{TOPIC}**",
    "diploma": "**ПОЯСНИТЕЛЬНАЯ ЗАПИСКА**\n{WORK}\nна тему\n**{TOPIC}**",
}


def _or_placeholder(value, placeholder):
    value = "" if value is None else str(value).strip()
    return value or placeholder


def _title_page(doc, c, kind):
    _plain(doc, "", "TitleFirst")
    for _ in range(6 if kind != "course" else 2):
        _plain(doc, "", "TitleGap")
    header = c.get("header") or ("Министерство образования Республики Беларусь\n\nУчреждение образования\n"
                                 "БЕЛОРУССКИЙ ГОСУДАРСТВЕННЫЙ УНИВЕРСИТЕТ\nИНФОРМАТИКИ И РАДИОЭЛЕКТРОНИКИ")
    for line in header.split("\n"):
        _plain(doc, line, "TitleCenter")
    fac = "\n".join(x for x in (c.get("faculty"), c.get("department")) if x)
    if fac:
        for line in fac.split("\n"):
            _plain(doc, line, "TitleLeft" if kind == "diploma" else "TitleCenter")
    if kind == "course" and c.get("discipline"):
        _plain(doc, f"Дисциплина: {c['discipline']}", "TitleCenter")
    if c.get("head"):
        for line in (f"К защите допустить:", f"Заведующий кафедрой {c.get('dept_short', '')}",
                     f"____________{c['head']}"):
            _plain(doc, line, "TitleLeft")
    _plain(doc, "", "TitleGap")
    block = c.get("title_block") or TITLES[kind].format(**c)
    for line in block.split("\n"):
        _plain(doc, line, "TitleBig" if line.startswith("**") else "TitleCenter")
    if c.get("code"):
        _plain(doc, c["code"], "TitleCenter")
    _plain(doc, "", "TitleGap")
    signers = c.get("signers")
    if not signers and c.get("student"):
        g = f" гр. {c['group']}" if c.get("group") else ""
        signers = [[f"Выполнил: студент{g}" if kind == "lab" else f"Студент{g}", c["student"]]]
        if c.get("teacher"):
            signers.append(["Проверил:" if kind == "lab" else "Руководитель", c["teacher"]])
    if signers:
        for a, b in signers:
            _plain(doc, f"{a}\t{b}", "TitleLeft")
    for _ in range(4):
        _plain(doc, "", "TitleGap")
    _plain(doc, f"{c.get('city', 'Минск')} {c.get('year', '')}".strip(), "TitleCenter")


def cmd_init(cfg_path, out):
    c = json.load(open(cfg_path, encoding="utf-8-sig"))
    kind = c.get("type", "lab")
    c.setdefault("number", ""); c.setdefault("discipline", ""); c.setdefault("topic", "")
    c["TOPIC"] = c["topic"].upper()
    work = c.get("work_type") or ("work" if any(x in str(c.get("code", "")).upper() for x in ("КР", "ДР")) else "project")
    if kind == "diploma":
        c["WORK"] = "к дипломной работе" if work == "work" else "к дипломному проекту"
    else:
        c["WORK"] = "к курсовой работе" if work == "work" else "к курсовому проекту"
    doc = OpenDocumentText()
    setup_styles(doc, c.get("section_new_page", True), c.get("toc_page_start"))
    _title_page(doc, c, kind)

    if c.get("abstract"):
        para(doc, "Реферат", "NoNumberHeading")
        doc.text.addElement(P(stylename="Normal"))
        for line in ([c["abstract_header"]] if c.get("abstract_header") else []) + c["abstract"].split("\n"):
            para(doc, line)
    for i in range(c.get("assignment_pages", 0)):
        para(doc, f"[Бланк задания, лист {i + 1}]", "NoNumberPage")
    toc = c.get("toc", kind != "lab")
    if toc:
        para(doc, "Содержание", "TocHeading")
        doc.text.addElement(P(stylename="Normal"))
        t = TableOfContent(name="TOC", stylename="Contents1")
        src = TableOfContentSource(outlinelevel=3, indexscope="document", useoutlinelevel="true")
        for lvl in (1, 2, 3):
            tpl = TableOfContentEntryTemplate(outlinelevel=lvl, stylename=f"Contents{lvl}")
            tpl.addElement(IndexEntryChapter(outlinelevel=lvl, display="number"))
            tpl.addElement(IndexEntryText())
            tpl.addElement(IndexEntryTabStop(type="right", leaderchar="."))
            tpl.addElement(IndexEntryPageNumber())
            src.addElement(tpl)
        t.addElement(src)
        for child in list(src.childNodes):
            if child.tagName == "text:index-title-template":
                src.removeChild(child)
        doc.text.addElement(t)
    doc.meta.addElement(Title(text=c.get("topic", "")))
    doc.meta.addElement(Creator(text=c.get("student", "")))
    save(doc, out)
    print("ok", out)


# ---------------------------------------------------------------- figures

def _dummy_png():
    path = os.path.join(tempfile.gettempdir(), "bsuir_figure_placeholder.png")
    if os.path.isfile(path) and os.path.getsize(path) > 0:
        return path
    w, h = 900, 560
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    raw = bytearray()
    for y in range(h):
        raw.append(0)
        for x in range(w):
            edge = x < 4 or y < 4 or x >= w - 4 or y >= h - 4
            raw += b"\x66\x66\x66" if edge else b"\xe6\xe6\xe6"
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b"")
    open(path, "wb").write(png)
    return path


def _image_size(path):
    try:
        from PIL import Image as PILImage
        with PILImage.open(path) as im:
            dpi = im.info.get("dpi", (96, 96))
            return im.size[0], im.size[1], dpi[0] or 96, dpi[1] or 96
    except Exception:
        return 900, 560, 96, 96


def add_figure(doc, path, width_cm):
    if not os.path.isfile(path):
        path = _dummy_png()
    w_px, h_px, dpi_x, dpi_y = _image_size(path)
    if width_cm is None:
        width_cm = min(w_px / dpi_x * 2.54, TEXT_W_CM)
    width_cm = min(width_cm, TEXT_W_CM)
    height_cm = width_cm * h_px / w_px
    if height_cm > 22.0:
        width_cm *= 22.0 / height_cm
        height_cm = 22.0
    href = doc.addPicture(path)
    frame = Frame(width=f"{width_cm:.2f}cm", height=f"{height_cm:.2f}cm", anchortype="as-char")
    frame.addElement(Image(href=href, type="simple"))
    p = P(stylename="Figure")
    p.addElement(frame)
    doc.text.addElement(p)
    doc.text.addElement(P(stylename="FigureGap"))


# ---------------------------------------------------------------- tables

def add_table(doc, rows):
    rows = [r for r in rows if not re.fullmatch(r"[\s|:\-]+", r)]
    if not rows:
        return
    cells = [[x.strip() for x in r.strip().strip("|").split("|")] for r in rows]
    n = max(len(r) for r in cells)
    lens = []
    mins = []
    for j in range(n):
        longest = max((len(r[j]) for r in cells if j < len(r)), default=4)
        word = max((max((len(w) for w in r[j].split()), default=1) for r in cells if j < len(r)), default=4)
        lens.append(max(longest, 4))
        mins.append(0.36 * word)
    avail = TEXT_W_CM - 0.3 * n
    if sum(mins) > avail:
        mins = [m * avail / sum(mins) for m in mins]
    tw = [0.0] * n
    free = list(range(n))
    left = avail
    while free:
        total = float(sum(lens[i] for i in free))
        fixed = False
        for i in free:
            w = left * lens[i] / total
            if w < mins[i]:
                tw[i] = mins[i]
                left -= mins[i]
                free.remove(i)
                fixed = True
                break
        if not fixed:
            for i in free:
                tw[i] = left * lens[i] / total
            break
    widths = [0.3 + x for x in tw]
    idx = len(doc.automaticstyles.childNodes)
    ts = Style(name=f"TableStyle{idx}", family="table")
    ts.addElement(TableProperties(width=f"{TEXT_W_CM}cm", align="left", maybreakbetweenrows="false"))
    doc.automaticstyles.addElement(ts)
    t = Table(name=f"Table{idx}", stylename=f"TableStyle{idx}")
    for i in range(n):
        cs = Style(name=f"Col{idx}_{i}", family="table-column")
        cs.addElement(TableColumnProperties(columnwidth=f"{widths[i]:.3f}cm"))
        doc.automaticstyles.addElement(cs)
        t.addElement(TableColumn(stylename=f"Col{idx}_{i}"))
    rs = Style(name=f"Row{idx}", family="table-row")
    rs.addElement(TableRowProperties(keeptogether="always"))
    doc.automaticstyles.addElement(rs)
    header = TableHeaderRows()
    t.addElement(header)
    for i, r in enumerate(cells):
        tr = TableRow(stylename=f"Row{idx}")
        for j in range(n):
            cell = TableCell(stylename="Cell", valuetype="string")
            p = P(stylename="TableText")
            if i == 0:
                p.addElement(Span(stylename="Bold", text=r[j] if j < len(r) and r[j] else "–"))
            else:
                runs(p, r[j] if j < len(r) and r[j] else "–")
            cell.addElement(p)
            tr.addElement(cell)
        if i == 0:
            header.addElement(tr)
        else:
            t.addElement(tr)
    doc.text.addElement(t)


def _table_cell_style(doc):
    for st in doc.automaticstyles.getElementsByType(Style):
        if st.getAttribute("name") == "Cell":
            return
    s = Style(name="Cell", family="table-cell")
    s.addElement(TableCellProperties(border="0.5pt solid #000000", padding="0.15cm"))
    doc.automaticstyles.addElement(s)


# ---------------------------------------------------------------- add

def load_code(path, base):
    path = path.strip() if os.path.isabs(path.strip()) else os.path.join(base, path.strip())
    return open(path, encoding="utf-8").read().rstrip("\n").splitlines()


def _blank_para(doc):
    doc.text.addElement(P(stylename="Normal"))


def _ensure_blank(doc):
    for el in reversed(doc.text.childNodes):
        tag = getattr(el, "tagName", None)
        if tag not in ("text:p", "text:h", "table:table"):
            continue
        if tag == "text:p" and not extractText(el).strip():
            return
        if tag == "table:table":
            return
        _blank_para(doc)
        return


def _gap_before_code(doc):
    for el in reversed(doc.text.childNodes):
        if el.tagName == "table:table":
            return
        if el.tagName == "text:p":
            txt = extractText(el).strip()
            if txt and el.getAttribute("stylename") not in HEADINGS | {"Code", "Figure", "FigureCaption"}:
                doc.text.addElement(P(stylename="Normal"))
            return


def cmd_add(docp, md):
    doc = load(docp)
    _table_cell_style(doc)
    base = os.path.dirname(os.path.abspath(md))
    lines = open(md, encoding="utf-8-sig").read().splitlines()
    clean = []
    for i, line in enumerate(lines):
        if line.strip() == "\\newpage":
            nxt = next((l for l in lines[i + 1:] if l.strip()), "")
            if nxt.startswith("# ") or nxt.startswith("#! ") or nxt.startswith("#@ "):
                continue
        clean.append(line)
    lines = clean
    code, where, table, gap = False, False, [], False
    for line in lines + [""]:
        if code:
            if line.strip() == "```":
                code, gap = False, True
            else:
                para(doc, line, "Code", raw=True)
            continue
        s = line.rstrip()
        if s.lstrip().startswith("|"):
            table.append(s); continue
        if table:
            add_table(doc, table); table = []
            doc.text.addElement(P(stylename="Normal"))
        if s.startswith("```"):
            _gap_before_code(doc); code = True; continue
        if s.startswith("@code "):
            _gap_before_code(doc)
            for cl in load_code(s[6:], base):
                para(doc, cl, "Code", raw=True)
            gap = True; continue
        if s.startswith("@endapp "):
            _ensure_blank(doc)
            p = P(stylename="AppendixEnd")
            p.addText("Окончание приложения " + s[8:].strip())
            doc.text.addElement(p)
            continue
        if not s.startswith("  "):
            where = False
        if not s.strip():
            continue
        m = RE_IMG.match(s); f = RE_FORM.match(s) or RE_BT_FORM.match(s)
        if gap:
            if not (m or s.startswith("#") or s == "\\newpage" or re.match(r"^Таблица [\dА-Я]", s)):
                doc.text.addElement(P(stylename="Normal"))
            gap = False
        if m:
            _ensure_blank(doc)
            path = m.group(1) if os.path.isabs(m.group(1)) else os.path.join(base, m.group(1))
            add_figure(doc, path, float(m.group(2)) if m.group(2) else None)
        elif f:
            _ensure_blank(doc)
            p = P(stylename="Formula")
            p.addElement(Tab())
            formula_runs(p, f.group(1).strip())
            if f.group(2):
                p.addElement(Tab())
                p.addText(f.group(2))
            doc.text.addElement(p)
            _blank_para(doc)
        elif s.startswith("#@ "):
            letter, kind_, title = [x.strip() for x in s[3:].split("|")]
            p = H(outlinelevel=1, stylename="AppendixHeading")
            p.addText(f"ПРИЛОЖЕНИЕ {letter}")
            p.addElement(LineBreak())
            p.addText(f"({kind_})")
            p.addElement(LineBreak())
            p.addText(title)
            doc.text.addElement(p)
            _blank_para(doc)
        elif s.startswith("#! "):
            p = H(outlinelevel=1, stylename="StructHeading")
            runs(p, s[3:])
            doc.text.addElement(p)
            _blank_para(doc)
        elif s.startswith("#= "):
            para(doc, s[3:], "PlainHeading")
            _blank_para(doc)
        elif s.startswith("#^ "):
            _ensure_blank(doc)
            p = H(outlinelevel=1, stylename="Heading1NoBreak")
            runs(p, s[3:])
            doc.text.addElement(p)
            _blank_para(doc)
        elif s.startswith("#"):
            lvl = len(s) - len(s.lstrip("#"))
            title = s[lvl:].strip()
            if lvl == 1 and title.lower() in UNNUMBERED:
                p = H(outlinelevel=1, stylename="StructHeading")
            else:
                if lvl >= 2:
                    prev = next((el for el in reversed(doc.text.childNodes)
                                 if getattr(el, "tagName", None) in ("text:p", "text:h", "table:table")), None)
                    prev_tag = getattr(prev, "tagName", None)
                    prev_style = _style_of(prev) if prev is not None and prev_tag in ("text:p", "text:h") else ""
                    need_blank = False
                    if prev is not None and prev_style != "PageBreak":
                        if prev_style not in HEADINGS:
                            need_blank = not (prev_style == "Normal" and not extractText(prev).strip())
                        elif prev_style in ("Heading2", "Heading3"):
                            need_blank = True
                    if need_blank:
                        doc.text.addElement(P(stylename="Normal"))
                p = H(outlinelevel=min(lvl, 3), stylename=f"Heading{min(lvl, 3)}")
            runs(p, title)
            doc.text.addElement(p)
            _blank_para(doc)
        elif s == "\\newpage":
            doc.text.addElement(P(stylename="PageBreak"))
        elif s.startswith("где "):
            p = P(stylename="Where")
            formula_runs(p, s)
            doc.text.addElement(p)
            where = True
        elif where and s.startswith("  "):
            p = P(stylename="WhereCont")
            formula_runs(p, s.strip())
            doc.text.addElement(p)
        elif re.match(r"^Рисунок [\dА-Я]", s):
            para(doc, s, "FigureCaption")
            _blank_para(doc)
        elif re.match(r"^Таблица [\dА-Я]", s):
            _ensure_blank(doc)
            para(doc, s, "TableCaption")
        elif RE_ITEM.match(s):
            m2 = RE_ITEM.match(s)
            level = 1 if len(m2.group(1)) >= 2 else 0
            marker = m2.group(2)
            if marker in ("- ", "– "):
                marker = "–\u00A0"
            elif marker[0].isdigit() and marker.rstrip().endswith(")"):
                marker = marker.rstrip()[:-1] + " "
            p = P(stylename="Sublist" if level else "ListPara")
            p.addText(marker)
            runs(p, s[m2.end():])
            doc.text.addElement(p)
        else:
            body = re.sub(r"^(\[\d+\]) ", "\\1\u00a0", s.strip())
            para(doc, body)
    save(doc, docp)
    print("ok")


# ---------------------------------------------------------------- lint

def _style_of(el):
    return el.getAttribute("stylename") or ""


def _walk(el):
    for child in el.childNodes:
        if child.tagName in ("text:p", "text:h"):
            yield child
        elif child.tagName in ("text:index-body", "text:table-of-content"):
            continue
        elif hasattr(child, "childNodes"):
            yield from _walk(child)


def lint(doc):
    warn = []
    blocks = list(_walk(doc.text))
    heads = [el for el in blocks if el.tagName == "text:h"]
    figs, tabs, apps, cites, bib, holes = [], [], [], [], [], []
    in_bib = False
    text_all = []
    for el in blocks:
        sn = _style_of(el)
        tx = extractText(el).strip()
        holes.extend(re.findall(r"\[\[(.+?)\]\]", tx))
        if sn in HEADINGS:
            in_bib = "источник" in tx.lower()
            if tx.endswith(".") and sn != "AppendixHeading":
                warn.append(f"точка в конце заголовка: {tx[:50]}")
        if sn == "FigureCaption":
            figs.append(tx.split()[1] if len(tx.split()) > 1 else "?")
            if tx.endswith("."):
                warn.append(f"точка в конце подписи: {tx[:50]}")
        elif sn == "TableCaption":
            if not tx.startswith("Продолжение таблицы"):
                tabs.append(tx.split()[1] if len(tx.split()) > 1 else "?")
        elif sn == "AppendixHeading":
            apps.append(tx.split()[1] if len(tx.split()) > 1 else "?")
        elif sn == "Formula":
            if not re.search(r"\(\d+(?:\.\d+)?\)\s*$", tx):
                warn.append(f"формула без номера: {tx[:50]}")
        elif in_bib and re.match(r"^\[\d+\]", tx):
            bib.append(int(re.match(r"^\[(\d+)\]", tx).group(1)))
        elif sn not in HEADINGS and sn != "Code":
            text_all.append(tx)
            for m in re.finditer(r"\[(\d+(?:\s*[,–-]\s*\d+)*)\]", tx):
                for part in re.split(r"\s*,\s*", m.group(1)):
                    a = re.split(r"\s*[–-]\s*", part)
                    cites.extend(range(int(a[0]), int(a[-1]) + 1))
    cnt, in_app = [0, 0, 0], False
    for el in heads:
        sn = _style_of(el)
        if sn in ("AppendixHeading", "StructHeading"):
            in_app = sn == "AppendixHeading"
        if sn not in ("Heading1", "Heading1NoBreak", "Heading2", "Heading3") or in_app:
            continue
        lvl = 0 if sn in ("Heading1", "Heading1NoBreak") else int(sn[-1]) - 1
        cnt[lvl] += 1
        cnt[lvl + 1:] = [0] * (2 - lvl)
        m = RE_HNUM.match(extractText(el))
        if not m:
            continue
        want = ".".join(map(str, cnt[:lvl + 1]))
        if m.group(1) != want:
            warn.append(f"номер заголовка {m.group(1)} не совпадает с автономером {want}: {extractText(el)[m.end():][:40]}")
    for t in doc.text.getElementsByType(Table):
        prev = t.previousSibling
        while prev is not None and prev.tagName not in ("text:p", "text:h"):
            prev = prev.previousSibling
        if prev is None or _style_of(prev) != "TableCaption":
            warn.append("таблица без заголовка «Таблица N – ...» над ней")
    joined = " ".join(text_all).lower().replace("\xa0", " ")
    for kind, nums, stem in (("рисунок", figs, "рисун"), ("таблица", tabs, "таблиц"), ("приложение", apps, "приложени")):
        for n in nums:
            if not re.search(stem + r"\w*\s+(\S+\s+)?" + re.escape(n.lower()), joined):
                warn.append(f"нет ссылки в тексте: {kind} {n}")
    first = list(dict.fromkeys(cites))
    if first != sorted(first):
        warn.append(f"источники цитируются не по порядку: {first[:15]}")
    for n in set(bib) - set(cites):
        warn.append(f"нет ссылки на источник [{n}]")
    for n in set(cites) - set(bib):
        if bib:
            warn.append(f"ссылка [{n}] без записи в списке")
    if holes:
        warn.append("плейсхолдеры, сообщите пользователю: " + "; ".join(dict.fromkeys(holes)))
    return warn


# ---------------------------------------------------------------- fix / preview

def _uno_python():
    for py in ("/usr/bin/python3", sys.executable, "python3"):
        try:
            if subprocess.run([py, "-c", "import uno"], capture_output=True).returncode == 0:
                return py
        except Exception:
            pass
    return None


def _lo_update(odt, pdf=None):
    helper = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lo_update.py")
    py = _uno_python()
    if py is None:
        return "LibreOffice UNO недоступен; обновите содержание вручную (Ctrl+A, F9)"
    args = [py, helper, os.path.abspath(odt)] + ([os.path.abspath(pdf)] if pdf else [])
    try:
        r = subprocess.run(args, capture_output=True, timeout=300)
        out = (r.stdout + r.stderr).decode("utf-8", "replace").strip()
        if r.returncode != 0:
            return f"LibreOffice: {out or 'error'}"
        return out
    except Exception as e:
        return f"LibreOffice недоступен ({e}); обновите содержание вручную (Ctrl+A, F9)"


def _lo_pdf(odt, pdf):
    outdir = os.path.dirname(os.path.abspath(pdf))
    try:
        subprocess.run(["soffice", "--headless", "--norestore", "--convert-to", "pdf",
                        "--outdir", outdir, os.path.abspath(odt)],
                       capture_output=True, timeout=300)
        produced = os.path.join(outdir, os.path.splitext(os.path.basename(odt))[0] + ".pdf")
        if os.path.abspath(produced) != os.path.abspath(pdf) and os.path.isfile(produced):
            os.replace(produced, pdf)
    except Exception as e:
        print(f"PDF: {e}")


def _prepare_pdf(docp, pdf=None):
    msg = _lo_update(docp, None)
    if msg:
        print(msg)
    try:
        d = load(docp)
        for el in d.text.getElementsByType(IndexTitle):
            el.parentNode.removeChild(el)
        save(d, docp)
    except Exception:
        pass
    if pdf:
        _lo_pdf(docp, pdf)


def _pdf_pages(pdf):
    try:
        out = subprocess.run(["pdfinfo", pdf], capture_output=True, text=True).stdout
        m = re.search(r"Pages:\s+(\d+)", out)
        return int(m.group(1)) if m else 0
    except Exception:
        return 0


def _pdf_text_pages(pdf):
    try:
        out = subprocess.run(["pdftotext", "-layout", pdf, "-"], capture_output=True, text=True).stdout
        pages = out.split("\f")
        while pages and not pages[-1].strip():
            pages.pop()
        return pages
    except Exception:
        return []


def cmd_fix(docp, pdf=False):
    doc = load(docp)
    warn = lint(doc)
    save(doc, docp)
    pdf_path = os.path.splitext(os.path.abspath(docp))[0] + ".pdf" if pdf else None
    _prepare_pdf(docp, pdf_path)
    if pdf_path and os.path.isfile(pdf_path):
        n = _pdf_pages(pdf_path)
        pages = _pdf_text_pages(pdf_path)
        img_pages = set()
        try:
            out = subprocess.run(["pdfimages", "-list", pdf_path], capture_output=True, text=True).stdout
            for line in out.splitlines()[2:]:
                parts = line.split()
                if parts and parts[0].isdigit():
                    img_pages.add(int(parts[0]))
        except Exception:
            pass
        for i, txt in enumerate(pages, 1):
            body = re.sub(r"\s", "", txt)
            if len(body) < 150 and i not in (1,) and i not in img_pages:
                warn.append(f"layout: стр. {i} почти пустая")
            if i in img_pages and "Рисунок" not in txt:
                warn.append(f"layout: стр. {i}: рисунок и подпись на разных страницах")
        print(f"pages={n}")
    print("\n".join(dict.fromkeys(warn)) or "lint: ok")


def cmd_preview(docp, outdir, pages=""):
    os.makedirs(outdir, exist_ok=True)
    pdf = os.path.abspath(docp)
    if not pdf.lower().endswith(".pdf"):
        pdf = os.path.join(tempfile.gettempdir(), "bsuir_preview.pdf")
        _prepare_pdf(os.path.abspath(docp), pdf)
    nums = [int(x) for x in pages.split(",") if x.strip()]
    if nums:
        for n in nums:
            prefix = os.path.join(outdir, f"page_{n:02d}")
            subprocess.run(["pdftoppm", "-f", str(n), "-l", str(n), "-png", "-r", "96", pdf, prefix], check=False)
            for cand in (f"{prefix}-{n}.png", f"{prefix}-{n:02d}.png"):
                if os.path.isfile(cand):
                    os.replace(cand, f"{prefix}.png")
                    break
            print(f"{prefix}.png")
    else:
        prefix = os.path.join(outdir, "page")
        subprocess.run(["pdftoppm", "-png", "-r", "60", pdf, prefix], check=False)
        files = sorted(f for f in os.listdir(outdir) if f.startswith("page-") and f.endswith(".png"))
        try:
            from PIL import Image as PILImage
            W, H, COLS, ROWS = 595, 842, 4, 3
            for s0 in range(0, len(files), COLS * ROWS):
                chunk = files[s0:s0 + COLS * ROWS]
                rows = -(-len(chunk) // COLS)
                sheet = PILImage.new("RGB", (W * COLS, H * rows), "white")
                for i, f in enumerate(chunk):
                    im = PILImage.open(os.path.join(outdir, f)).convert("RGB")
                    im.thumbnail((W, H))
                    sheet.paste(im, ((i % COLS) * W, (i // COLS) * H))
                path = os.path.join(outdir, f"sheet_{s0 + 1:02d}.png")
                sheet.save(path)
                print(path)
        except Exception:
            for f in files:
                print(os.path.join(outdir, f))
    print(f"pages={_pdf_pages(pdf)}")


def cmd_build(cfg, out, chunks, pdf=False):
    tmp = out + ".tmp.odt"
    with contextlib.redirect_stdout(io.StringIO()):
        cmd_init(cfg, tmp)
        for ch in chunks:
            cmd_add(tmp, ch)
    try:
        os.replace(tmp, out)
    except PermissionError:
        os.remove(tmp)
        sys.exit(f"error: {out} is locked (open in LibreOffice?). Close it and rerun build.")
    cmd_fix(out, pdf)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    cmd, *rest = sys.argv[1:]
    flags = [x for x in rest if x.startswith("--")]
    rest = [x for x in rest if not x.startswith("--")]
    cmds = {"init": lambda: cmd_init(*rest[:2]), "add": lambda: cmd_add(*rest[:2]),
            "fix": lambda: cmd_fix(rest[0], "--pdf" in flags),
            "build": lambda: cmd_build(rest[0], rest[1], rest[2:], "--pdf" in flags),
            "preview": lambda: cmd_preview(*rest[:3])}
    if cmd not in cmds:
        print(__doc__)
        sys.exit(1)
    cmds[cmd]()
