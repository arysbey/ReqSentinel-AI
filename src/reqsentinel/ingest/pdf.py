"""Text PDF → canonical blocks with page and line-on-page references.

Layout is reconstructed from the text layer only (no OCR): font size marks headings, bullet and
numbering patterns mark list items, sentence punctuation decides where wrapped lines are joined.
Pages without a text layer are reported; the document is then flagged as partially extracted.
"""
from __future__ import annotations

import io
import re
from collections import Counter

from ..errors import CorruptedDocument, NoExtractableText, ProtectedDocument
from ..models import Block, BlockKind, Section
from .markdown import _Builder

_LIST_START = re.compile(r"^(?:[•●▪◦‣·*\-–—]|\(?\d{1,3}[.)]|[A-Za-zА-Яа-яЁё]{1,6}[-–]?\d{1,4}(?:\.\d+)*[.):])\s+\S")
_BULLET = re.compile(r"^([•●▪◦‣·*\-–—]|\(?\d{1,3}[.)])\s+")
_SENTENCE_END = (".", "!", "?", ":", ";", "…", "»", '"', ")")
_MIN_PAGE_CHARS = 8
_MIN_SCAN_PAGE_CHARS = 60  # a page with an image and less text than this is treated as a scan


def _has_images(page) -> bool:
    try:
        resources = page.get("/Resources")
        resources = resources.get_object() if resources is not None else {}
        xobjects = resources.get("/XObject")
        xobjects = xobjects.get_object() if xobjects is not None else {}
        return any(xobjects[name].get_object().get("/Subtype") == "/Image" for name in xobjects)
    except Exception:  # noqa: BLE001 - a damaged resource dictionary must not abort text extraction
        return False


def _page_lines(page) -> list[tuple[str, float]]:
    """Return [(line text, dominant font size)] for one page; sizes are 0.0 when unavailable."""
    pieces: list[tuple[str, float]] = []

    def visitor(text, cm, tm, font_dict, font_size):  # noqa: ANN001 - pypdf callback signature
        if text:
            scale = abs(tm[3]) if tm and tm[3] else 1.0
            pieces.append((text, round(float(font_size or 0) * scale, 1)))

    try:
        plain = page.extract_text(visitor_text=visitor) or ""
    except Exception:  # noqa: BLE001 - a broken content stream must not abort the other pages
        raise
    lines: list[tuple[str, float]] = []
    buffer: list[tuple[str, float]] = []

    def flush() -> None:
        text = " ".join("".join(piece for piece, _ in buffer).split())
        if text:
            weights: Counter[float] = Counter()
            for piece, size in buffer:
                weights[size] += len(piece.strip())
            lines.append((text, weights.most_common(1)[0][0] if weights else 0.0))
        buffer.clear()

    for piece, size in pieces:
        chunks = piece.split("\n")
        for index, chunk in enumerate(chunks):
            if index:
                flush()
            if chunk:
                buffer.append((chunk, size))
    flush()
    if not lines and plain.strip():  # visitor produced nothing usable: fall back to the plain text layer
        lines = [(" ".join(line.split()), 0.0) for line in plain.splitlines() if line.strip()]
    return lines


def parse_pdf(data: bytes) -> tuple[list[Block], list[Section], int, list[str], bool]:
    """Return (blocks, sections, page count, warnings, extraction_complete)."""
    try:
        from pypdf import PdfReader
        from pypdf.errors import PyPdfError
    except ImportError as exc:  # pragma: no cover - dependency is pinned
        raise CorruptedDocument("Не установлен пакет pypdf.", "Установите зависимости проекта.") from exc

    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted:
            try:
                unlocked = reader.decrypt("")
            except Exception as exc:  # noqa: BLE001
                raise ProtectedDocument(
                    "PDF зашифрован, и расшифровать его не удалось.",
                    "Снимите защиту с файла или передайте исходный текст в Markdown.",
                ) from exc
            if not unlocked:
                raise ProtectedDocument(
                    "PDF защищён паролем — прочитать текст невозможно.",
                    "Сохраните копию без пароля и повторите запуск.",
                )
        page_count = len(reader.pages)
    except ProtectedDocument:
        raise
    except (PyPdfError, ValueError, KeyError, TypeError, OSError, RecursionError, AttributeError) as exc:
        raise CorruptedDocument(
            f"Файл не удалось прочитать как PDF: повреждена структура ({type(exc).__name__}).",
            "Проверьте, что файл открывается в программе просмотра PDF, и пересохраните его.",
        ) from exc
    if page_count == 0:
        raise CorruptedDocument("В PDF нет ни одной страницы.", "Проверьте исходный файл.")

    warnings: list[str] = []
    pages: list[list[tuple[str, float]]] = []
    unreadable: list[int] = []
    for number in range(1, page_count + 1):
        try:
            lines = _page_lines(reader.pages[number - 1])
        except Exception as exc:  # noqa: BLE001 - page-level damage is reported, not fatal
            lines = []
            warnings.append(f"Страница {number}: ошибка извлечения текста ({type(exc).__name__}).")
        characters = sum(len(text) for text, _ in lines)
        # A scanned page often still carries a short text footer or page number: do not mistake it for content.
        if characters < _MIN_PAGE_CHARS or (characters < _MIN_SCAN_PAGE_CHARS and _has_images(reader.pages[number - 1])):
            unreadable.append(number)
            lines = []
        pages.append(lines)

    if len(unreadable) == page_count:
        raise NoExtractableText(
            "В PDF нет извлекаемого текста: похоже на скан или набор изображений. Проверка не выполнялась.",
            "Передайте текстовый PDF или Markdown. Распознавание изображений (OCR) агент не выполняет.",
        )
    complete = not unreadable and not warnings
    if unreadable:
        listed = ", ".join(map(str, unreadable))
        warnings.append(f"Нет извлекаемого текста на страницах: {listed}. Эти страницы не проверены.")

    all_lines = [(text, size) for page in pages for text, size in page]
    garbage = sum(text.count("�") + len(re.findall(r"\(cid:\d+\)", text)) for text, _ in all_lines)
    if garbage > max(5, sum(len(text) for text, _ in all_lines) // 50):
        warnings.append("Текстовый слой PDF содержит нераспознанные символы: часть текста могла извлечься с ошибками.")
        complete = False

    sizes: Counter[float] = Counter()
    for text, size in all_lines:
        if size:
            sizes[size] += len(text)
    body_size = sizes.most_common(1)[0][0] if sizes else 0.0
    heading_sizes = sorted({size for size in sizes if body_size and size >= body_size * 1.12}, reverse=True)

    builder = _Builder()
    for page_number, lines in enumerate(pages, start=1):
        paragraph: list[str] = []
        start_line = 0
        last_line = 0
        kind = BlockKind.PARAGRAPH
        marker: str | None = None

        for line_number, (text, size) in enumerate(lines, start=1):
            is_heading = bool(heading_sizes) and size in heading_sizes and len(text) <= 160
            if is_heading:
                _flush(builder, paragraph, kind, marker, page_number, start_line, last_line)
                paragraph, kind, marker = [], BlockKind.PARAGRAPH, None
                level = min(heading_sizes.index(size) + 1, 6)
                previous = builder.blocks[-1] if builder.blocks else None
                if (previous and previous.kind is BlockKind.HEADING and previous.page == page_number
                        and previous.line_end == line_number - 1 and previous.level == level):
                    # a heading wrapped onto the next line: extend instead of opening a new section
                    previous.text = f"{previous.text} {text}"
                    previous.line_end = line_number
                    builder.sections[-1].title = previous.text
                    builder.sections[-1].path[-1] = previous.text
                else:
                    builder.heading(text, level, page=page_number, line_start=line_number, line_end=line_number)
                continue
            starts_item = bool(_LIST_START.match(text))
            if paragraph and (starts_item or paragraph[-1].endswith(_SENTENCE_END)):
                _flush(builder, paragraph, kind, marker, page_number, start_line, last_line)
                paragraph, kind, marker = [], BlockKind.PARAGRAPH, None
            if not paragraph:
                start_line = line_number
                bullet = _BULLET.match(text)
                if bullet:
                    kind, marker, text = BlockKind.LIST_ITEM, bullet.group(1), text[bullet.end():]
            paragraph.append(text)
            last_line = line_number
        _flush(builder, paragraph, kind, marker, page_number, start_line, last_line)
    return builder.blocks, builder.sections, page_count, warnings, complete


def _flush(builder: _Builder, paragraph: list[str], kind: BlockKind, marker: str | None, page: int,
           line_start: int, line_end: int) -> None:
    if paragraph:
        builder.add(kind, " ".join(paragraph), page=page, line_start=line_start, line_end=line_end, marker=marker,
                    level=1 if kind is BlockKind.LIST_ITEM else None)
