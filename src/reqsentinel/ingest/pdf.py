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
from ..textnorm import shorten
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

    numbered, dropped = _drop_page_furniture(pages)
    if dropped:
        listed = "; ".join(f"«{shorten(text, 40)}»" for text in list(dict.fromkeys(dropped))[:5])
        more = "" if len(set(dropped)) <= 5 else f" и ещё {len(set(dropped)) - 5}"
        warnings.append("Колонтитулы и номера страниц, повторяющиеся на страницах, не включены в анализируемый текст "
                        f"(например: {listed}{more}).")

    builder = _Builder()
    paragraph: list[str] = []
    start_page = start_line = last_page = last_line = 0
    kind = BlockKind.PARAGRAPH
    marker: str | None = None
    carried = 0

    def flush() -> None:
        _flush(builder, paragraph, kind, marker, start_page, start_line, last_line, last_page)

    for page_number, lines in enumerate(numbered, start=1):
        for position, (line_number, text, size) in enumerate(lines):
            is_heading = bool(heading_sizes) and size in heading_sizes and len(text) <= 160
            if position == 0 and paragraph:
                # A paragraph cut by the page break continues on the next page when it did not end a sentence and
                # the next page starts with a lower-case continuation rather than a heading or a new list item.
                continues = (not is_heading and not paragraph[-1].endswith(_SENTENCE_END) and not _LIST_START.match(text)
                             and text[:1].islower())
                if continues:
                    carried += 1
                else:
                    flush()
                    paragraph, kind, marker = [], BlockKind.PARAGRAPH, None
            if is_heading:
                flush()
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
                flush()
                paragraph, kind, marker = [], BlockKind.PARAGRAPH, None
            if not paragraph:
                start_page, start_line = page_number, line_number
                bullet = _BULLET.match(text)
                if bullet:
                    kind, marker, text = BlockKind.LIST_ITEM, bullet.group(1), text[bullet.end():]
            paragraph.append(text)
            last_page, last_line = page_number, line_number
    flush()
    if carried:
        warnings.append(f"Абзацев, разорванных границей страницы и склеенных при чтении: {carried}; их место указано "
                        "как диапазон страниц.")
    return builder.blocks, builder.sections, page_count, warnings, complete


_PAGE_NUMBER = re.compile(r"^(?:(?:стр\.?|страница|page|p\.)\s*)?[-–—]?\s*\d{1,4}\s*(?:(?:из|of|/)\s*\d{1,4})?\s*[-–—]?$",
                          re.IGNORECASE)


_OBLIGATION = re.compile(r"долж(?:ен|на|но|ны)\b|обязан\w*|не допускается|\bshall\b|\bmust\b|\brequired\b", re.IGNORECASE)
MAX_FURNITURE_CHARS = 40  # a longer line is content, however often it repeats
MIN_PAGES_FOR_REPETITION = 3  # two pages cannot show what "repeats": a repeated sentence may be content


def _drop_page_furniture(pages: list[list[tuple[str, float]]]) -> tuple[list[list[tuple[int, str, float]]], list[str]]:
    """Number the lines of each page (1-based, as printed) and drop running headers, footers and page numbers.

    Returns (pages without furniture, the dropped lines). Only the first two and last two lines of a page are considered.
    A line is furniture if it is a bare number equal to its own page number («3», «стр. 3 из 9»); or, in documents of at
    least three pages with text, if it repeats verbatim at the top or bottom of at least half of those pages; or if it
    repeats with only its digits changed AND contains the number of its own page («Положение о лимитах — стр. 3»).
    A repetition-based line longer than 40 characters, or one that contains obligation wording, is content and is kept.
    """
    numbered = [[(index, text, size) for index, (text, size) in enumerate(lines, start=1)] for lines in pages]
    with_text = [lines for lines in numbered if lines]
    if len(with_text) < 2:
        return numbered, []
    threshold = max(2, (len(with_text) + 1) // 2)
    repetition_allowed = len(with_text) >= MIN_PAGES_FOR_REPETITION

    def edges(lines):
        return {index for index in (0, 1, len(lines) - 2, len(lines) - 1) if 0 <= index < len(lines)}

    def norm(text: str) -> str:
        return " ".join(text.lower().split())

    def shape(text: str) -> str:
        return re.sub(r"\d+", "#", norm(text))

    exact: Counter[str] = Counter()
    shapes: Counter[str] = Counter()
    for lines in with_text:
        exact.update({norm(lines[index][1]) for index in edges(lines)})
        shapes.update({shape(lines[index][1]) for index in edges(lines)})
    cleaned = []
    dropped: list[str] = []
    for page_number, lines in enumerate(numbered, start=1):
        drop = set()
        for index in edges(lines):
            text = lines[index][1].strip()
            own_number = str(page_number) in re.findall(r"\d+", text)
            repeated = ((repetition_allowed and exact[norm(text)] >= threshold) or (own_number and shapes[shape(text)] >= threshold))
            content = len(text) > MAX_FURNITURE_CHARS or bool(_OBLIGATION.search(text))
            if (own_number and _PAGE_NUMBER.match(text)) or (repeated and not content):
                drop.add(index)
                dropped.append(text)
        cleaned.append([line for index, line in enumerate(lines) if index not in drop])
    return cleaned, dropped


def _flush(builder: _Builder, paragraph: list[str], kind: BlockKind, marker: str | None, page: int,
           line_start: int, line_end: int, page_end: int | None = None) -> None:
    if paragraph:
        builder.add(kind, " ".join(paragraph), page=page, line_start=line_start, line_end=line_end, marker=marker,
                    page_end=page_end if page_end and page_end != page else None,
                    level=1 if kind is BlockKind.LIST_ITEM else None)
