"""Russian PDF report (reportlab) built from the same `ReportView` as the HTML report.

- Cyrillic: a TrueType font with Cyrillic glyphs is found on the system (or given by REQSENTINEL_PDF_FONT /
  REQSENTINEL_PDF_FONT_BOLD) and embedded; characters missing from it (✓, ✗, ⏎ …) are drawn with a symbol font when
  one is available. Text stays extractable (ToUnicode maps are embedded by reportlab).
- Every page carries the run's mode, model and commit in the header and «стр. N из M» in the footer; table headers
  repeat on each page; sections are PDF bookmarks.
"""
from __future__ import annotations

import io
import os
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

from ..errors import OutputError
from ..models import AnalysisRun
from .view import Bullets, Callout, Card, Para, Quote, ReportView, Sub, Table, build_view

REGULAR_CANDIDATES = (
    ("C:/Windows/Fonts/segoeui.ttf", "C:/Windows/Fonts/segoeuib.ttf"),
    ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
    ("C:/Windows/Fonts/calibri.ttf", "C:/Windows/Fonts/calibrib.ttf"),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ("/usr/share/fonts/dejavu/DejaVuSans.ttf", "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf"),
    ("/usr/share/fonts/TTF/DejaVuSans.ttf", "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf"),
    ("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
     "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
    ("/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
    ("/Library/Fonts/Arial.ttf", "/Library/Fonts/Arial Bold.ttf"),
)
SYMBOL_CANDIDATES = ("C:/Windows/Fonts/seguisym.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                     "/usr/share/fonts/dejavu/DejaVuSans.ttf", "/usr/share/fonts/TTF/DejaVuSans.ttf",
                     "/System/Library/Fonts/Apple Symbols.ttf")
PROBE = "АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯабвгдеёжзийклмнопрстуфхцчшщъыьэюя"

TONES = {"ok": ("#e6f4ec", "#0f7a4a"), "warn": ("#fdf3e2", "#8a5200"), "danger": ("#fdecea", "#b42318"),
         "info": ("#e8f1f9", "#1d5c8f"), "muted": ("#eef0f3", "#4b5563")}


@dataclass
class Fonts:
    regular: str
    bold: str
    symbol: str | None
    regular_glyphs: frozenset[int]
    symbol_glyphs: frozenset[int]
    missing: set[str]


_FONTS: Fonts | None = None


def _covers(path: str) -> frozenset[int] | None:
    from reportlab.pdfbase.ttfonts import TTFont

    try:
        font = TTFont("probe", path)
    except Exception:  # noqa: BLE001 - an unreadable or unsupported font file is simply skipped
        return None
    glyphs = frozenset(font.face.charToGlyph)
    return glyphs if all(ord(char) in glyphs for char in PROBE) else None


def load_fonts() -> Fonts:
    """Find and register fonts once per process. Raises OutputError (in Russian) when no Cyrillic font exists."""
    global _FONTS
    if _FONTS is not None:
        return _FONTS
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    candidates = list(REGULAR_CANDIDATES)
    custom = os.environ.get("REQSENTINEL_PDF_FONT")
    if custom:
        candidates.insert(0, (custom, os.environ.get("REQSENTINEL_PDF_FONT_BOLD") or custom))
    for regular, bold in candidates:
        if not Path(regular).is_file():
            continue
        glyphs = _covers(regular)
        if glyphs is None:
            continue
        bold = bold if Path(bold).is_file() and _covers(bold) is not None else regular
        pdfmetrics.registerFont(TTFont("RS-Regular", regular))
        pdfmetrics.registerFont(TTFont("RS-Bold", bold))
        pdfmetrics.registerFontFamily("RS-Regular", normal="RS-Regular", bold="RS-Bold", italic="RS-Regular",
                                      boldItalic="RS-Bold")
        symbol, symbol_glyphs = None, frozenset()
        for path in SYMBOL_CANDIDATES:
            if Path(path).is_file() and Path(path).resolve() != Path(regular).resolve():
                try:
                    font = TTFont("RS-Symbol", path)
                except Exception:  # noqa: BLE001
                    continue
                pdfmetrics.registerFont(font)
                symbol, symbol_glyphs = "RS-Symbol", frozenset(font.face.charToGlyph)
                break
        _FONTS = Fonts("RS-Regular", "RS-Bold", symbol, glyphs, symbol_glyphs, set())
        return _FONTS
    raise OutputError("Для PDF не найден шрифт с кириллицей.",
                      "Установите шрифт DejaVu Sans или укажите путь к .ttf в REQSENTINEL_PDF_FONT; Markdown и HTML "
                      "отчёты от шрифтов не зависят.")


def _markup(text: str | None, fonts: Fonts) -> str:
    """Escape for reportlab's paragraph markup; glyphs missing from the main font are drawn with the symbol font."""
    out: list[str] = []
    for char in text or "":
        code = ord(char)
        if char in "\n\t" or code in fonts.regular_glyphs or code < 32:
            out.append(escape(char) if code >= 32 else " ")
        elif fonts.symbol and code in fonts.symbol_glyphs:
            out.append(f'<font name="{fonts.symbol}">{escape(char)}</font>')
        else:
            fonts.missing.add(char)
            out.append(escape(char))
    return "".join(out)


def render_view_pdf(view: ReportView) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas as pdfcanvas
    from reportlab.platypus import (
        BaseDocTemplate,
        Frame,
        KeepTogether,
        ListFlowable,
        ListItem,
        PageTemplate,
        Paragraph,
        Spacer,
        TableStyle,
    )
    from reportlab.platypus import Table as RLTable

    fonts = load_fonts()
    m = lambda text: _markup(text, fonts)  # noqa: E731
    navy, teal, line, muted_color = colors.HexColor("#14233a"), colors.HexColor("#0f766e"), colors.HexColor("#d5dbe3"), colors.HexColor("#5b6574")

    def style(name: str, size: float = 8.6, leading: float | None = None, font: str | None = None, color=None, **extra):
        return ParagraphStyle(name, fontName=font or fonts.regular, fontSize=size, leading=leading or size * 1.32,
                              textColor=color or colors.HexColor("#141a23"), alignment=TA_LEFT, **extra)

    body = style("body")
    muted = style("muted", 8, color=muted_color)
    strong = style("strong", font=fonts.bold)
    h1 = style("h1", 16, 20, fonts.bold, navy, spaceAfter=4)
    h2 = style("h2", 12.5, 16, fonts.bold, navy, spaceBefore=10, spaceAfter=5)
    h2.keepWithNext = 1
    h3 = style("h3", 9.6, 12.5, fonts.bold, navy, spaceBefore=7, spaceAfter=3, keepWithNext=1)
    cell = style("cell", 7.6, 9.6)
    cell_small = style("cell_small", 6.8, 8.6)
    head_cell = style("head_cell", 7.4, 9.4, fonts.bold, navy)
    head_cell_small = style("head_cell_small", 6.4, 8.2, fonts.bold, navy)
    quote_style = style("quote", 8, 10.4, backColor=colors.HexColor("#f1f7f6"), borderColor=colors.HexColor("#9fcfc8"),
                        borderWidth=0.5, borderPadding=(3, 4, 3, 4), leftIndent=4, rightIndent=4, spaceBefore=3, spaceAfter=4)
    width = A4[0] - 32 * mm

    def callout(text: str, tone: str, label: str | None = None):
        back, fore = TONES.get(tone, TONES["info"])
        prefix = f"<b>{m(label)}.</b> " if label else ""
        return Paragraph(prefix + m(text), style(f"callout-{tone}", 8.8, 11.6, color=colors.HexColor(fore),
                                                 backColor=colors.HexColor(back), borderColor=colors.HexColor(fore),
                                                 borderWidth=0.6, borderPadding=(5, 6, 5, 6), leftIndent=6, rightIndent=6,
                                                 spaceBefore=6, spaceAfter=8))

    def table(item: Table):
        text_style = cell_small if item.small else cell
        weights = item.widths or [1.0] * len(item.header)
        total = sum(weights)
        widths = [width * weight / total for weight in weights]
        data = [[Paragraph(m(text), head_cell_small if item.small else head_cell) for text in item.header]]
        data += [[Paragraph(m(text), text_style) for text in row] for row in item.rows]
        result = RLTable(data, colWidths=widths, repeatRows=1, hAlign="LEFT")
        result.setStyle(TableStyle([
            ("GRID", (0, 0), (-1, -1), 0.4, line), ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eaf0f5")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 2.2),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2.6), ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
        ]))
        return [result, Spacer(1, 5)]

    def bullets(item: Bullets):
        entries = [ListItem(Paragraph(m(text), body), leftIndent=11, value=index if item.ordered else None)
                   for index, text in enumerate(item.items, start=1)]
        return [ListFlowable(entries, bulletType="1" if item.ordered else "bullet", start=1 if item.ordered else None,
                             bulletFontName=fonts.regular, bulletFontSize=7.5 if not item.ordered else 8.4, leftIndent=12,
                             bulletDedent=9), Spacer(1, 3)]

    def quote(item: Quote):
        return Paragraph(f"«{m(item.text)}»<br/><font size=\"6.8\" color=\"#5b6574\">{m(item.location)}</font>", quote_style)

    def card(item: Card):
        unverified = any(text == "не проверено" for text, _tone in item.badges)
        badges = "  ".join(f'<font color="{TONES.get(tone, TONES["info"])[1]}"><b>[{m(text)}]</b></font>' for text, tone in item.badges)
        header = RLTable([[Paragraph(m(item.title), style("card-title", 9.6, 12.4, fonts.bold, navy))],
                          [Paragraph(badges, style("card-badges", 7.6, 10))]], colWidths=[width], hAlign="LEFT")
        header.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#fff8eb" if unverified else "#f3f6f9")),
            ("LINEBEFORE", (0, 0), (0, -1), 2.2, colors.HexColor("#d9a441" if unverified else "#0f766e")),
            ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3), ("LEFTPADDING", (0, 0), (-1, -1), 6)]))
        fields = RLTable([[Paragraph(m(name), style("field-name", 7.6, 9.8, color=muted_color)), Paragraph(m(value), cell)]
                          for name, value in item.fields], colWidths=[width * 0.24, width * 0.76], hAlign="LEFT")
        fields.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 1.4),
                                    ("BOTTOMPADDING", (0, 0), (-1, -1), 1.4), ("LEFTPADDING", (0, 0), (-1, -1), 6),
                                    ("LINEBELOW", (0, 0), (-1, -2), 0.25, line)]))
        parts = [KeepTogether([header, fields])]  # moved to a new page if it does not fit; split only if longer than a page
        if item.quotes:
            label = Paragraph("Доказательства из документа:", style("ev", 7.8, 10, fonts.bold, navy, spaceBefore=3))
            parts.append(KeepTogether([label, quote(item.quotes[0])]))
            parts += [quote(entry) for entry in item.quotes[1:]]
        parts += [Paragraph(m(note), muted) for note in item.notes]
        parts.append(Spacer(1, 7))
        return parts

    story: list = []

    class Doc(BaseDocTemplate):
        def afterFlowable(self, flowable):  # noqa: N802 - reportlab hook name
            key = getattr(flowable, "_bookmark", None)
            if key:
                self.canv.bookmarkPage(key)
                self.canv.addOutlineEntry(flowable._bookmark_title, key, level=0, closed=False)

    def heading(text: str, key: str):
        paragraph = Paragraph(m(text), h2)
        paragraph._bookmark, paragraph._bookmark_title = key, text
        return paragraph

    story.append(Paragraph(m("ReqSentinel AI — FinTech Requirements Intelligence & Quality Gate"),
                           style("brand", 8, 10, fonts.bold, teal)))
    story.append(Paragraph(m(view.title), h1))
    story.append(Paragraph(m(view.header_line), muted))
    story.append(Spacer(1, 5))
    story.append(callout(view.verdict, view.verdict_tone, "Вывод"))
    if not view.live:
        story.append(callout(f"Режим {view.mode}: это не результат живого обращения к LLM; отчёт не может сдаваться как "
                             "итоговый.", "danger", "Внимание"))
    if view.provenance:
        story.append(callout(view.provenance, "info", "Происхождение отчёта"))
    toc = Paragraph("<b>Содержание:</b> " + m(" · ".join(section.title for section in view.sections)), muted)
    story += [toc, Spacer(1, 6)]
    for section in view.sections:
        story.append(heading(section.title, section.anchor))
        for item in section.blocks:
            if isinstance(item, Para):
                story.append(Paragraph(m(item.text), {"muted": muted, "strong": strong}.get(item.tone, body)))
                story.append(Spacer(1, 3))
            elif isinstance(item, Callout):
                story.append(callout(item.text, item.tone, item.label))
            elif isinstance(item, Bullets):
                story += bullets(item)
            elif isinstance(item, Table):
                story += table(item)
            elif isinstance(item, Quote):
                story.append(quote(item))
            elif isinstance(item, Sub):
                story.append(Paragraph(m(item.text), h3))
            elif isinstance(item, Card):
                story += card(item)
            else:
                raise TypeError(f"unknown report block {type(item).__name__}")

    header_text = view.header_line + ("" if view.live else f" · РЕЖИМ {view.mode}")
    historical = bool(view.provenance and view.provenance.startswith("Исторический"))

    class NumberedCanvas(pdfcanvas.Canvas):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._pages: list[dict] = []

        def showPage(self):  # noqa: N802 - reportlab API
            self._pages.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            total = len(self._pages)
            for state in self._pages:
                self.__dict__.update(state)
                self._decorate(total)
                super().showPage()
            super().save()

        def _decorate(self, total: int):
            page_width, page_height = A4
            self.saveState()
            self.setStrokeColor(line)
            self.setLineWidth(0.5)
            self.line(16 * mm, page_height - 11 * mm, page_width - 16 * mm, page_height - 11 * mm)
            self.setFont(fonts.regular, 7)
            self.setFillColor(muted_color)
            self.drawString(16 * mm, page_height - 9.4 * mm, header_text[:150])
            if historical:
                self.setFillColor(colors.HexColor("#8a5200"))
                self.drawRightString(page_width - 16 * mm, page_height - 9.4 * mm, "исторический прогон — не итоговый отчёт")
            self.setFillColor(muted_color)
            self.line(16 * mm, 11 * mm, page_width - 16 * mm, 11 * mm)
            self.drawString(16 * mm, 7.4 * mm, view.document_name[:90])
            self.drawRightString(page_width - 16 * mm, 7.4 * mm, f"стр. {self._pageNumber} из {total}")
            self.restoreState()

    buffer = io.BytesIO()
    doc = Doc(buffer, pagesize=A4, leftMargin=16 * mm, rightMargin=16 * mm, topMargin=15 * mm, bottomMargin=15 * mm,
              title=view.title, author="ReqSentinel AI", subject=view.header_line, creator="ReqSentinel AI")
    frame = Frame(doc.leftMargin, doc.bottomMargin, doc.width, doc.height, id="body")
    doc.addPageTemplates([PageTemplate(id="page", frames=[frame])])
    doc.build(story, canvasmaker=NumberedCanvas)
    return buffer.getvalue()


def render_pdf(run: AnalysisRun, note: str | None = None) -> bytes:
    return render_view_pdf(build_view(run, note))
