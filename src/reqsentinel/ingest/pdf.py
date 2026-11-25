"""Text PDF → canonical blocks with page and line-on-page references.

Layout is reconstructed from the text layer only (no OCR): font size marks headings, bullet and
numbering patterns mark list items, sentence punctuation decides where wrapped lines are joined.
Fragments are placed by their coordinates, so a table row is rebuilt from the cells that share a baseline
and a column start (the same block kinds as the Markdown parser: header and row with cells). Layouts whose
reading order cannot be restored reliably (several text columns) are read column by column and disclosed.
Pages without a text layer are reported; the document is then flagged as partially extracted.
"""
from __future__ import annotations

import io
import math
import re
from collections import Counter
from dataclasses import dataclass, field

from ..errors import CorruptedDocument, NoExtractableText, ProtectedDocument
from ..models import Block, BlockKind, Section
from ..textnorm import shorten
from .markdown import _Builder

_LIST_START = re.compile(r"^(?:[•●▪◦‣·*\-–—]|\(?\d{1,3}[.)]|[A-Za-zА-Яа-яЁё]{1,6}[-–]?\d{1,4}(?:\.\d+)*[.):])\s+\S")
_BULLET = re.compile(r"^([•●▪◦‣·*\-–—]|\(?\d{1,3}[.)])\s+")
_SENTENCE_END = (".", "!", "?", ":", ";", "…", "»", '"', ")")
_MIN_PAGE_CHARS = 8
_MIN_SCAN_PAGE_CHARS = 60  # a page with an image and less text than this is treated as a scan

_ROW_TOLERANCE = 0.4  # fragments whose baselines differ by less than this share of the font size are one visual row
_ANCHOR_TOLERANCE = 2.0  # points: two fragment starts this close are the same column start
_MIN_ANCHOR_GAP = 1.0  # a column start counts only if some cell is followed by a gap of this many font sizes
_EST_CHAR_WIDTH = 0.5  # share of the font size; text width is estimated, glyph metrics are not read
_WRAP_PITCH = 1.6  # a row closer than this many font sizes to a table row continues one of its cells
_PROSE_CELL_CHARS = 30  # multi-fragment rows whose fragments are all this long look like text columns
_MIN_PROSE_ROWS = 4


# ----------------------------------------------------------------------------- fragments, rows and lines


@dataclass
class _Frag:
    text: str
    x: float
    y: float
    size: float  # font size as the old parser measured it (used for headings)
    dev: float  # font size in page units (used for geometry)


@dataclass
class _Row:
    frags: list[_Frag]

    @property
    def y(self) -> float:
        return self.frags[0].y

    @property
    def dev(self) -> float:
        return max((frag.dev for frag in self.frags), default=1.0) or 1.0

    @property
    def text(self) -> str:
        return " ".join("".join(frag.text for frag in self.frags).split())

    @property
    def size(self) -> float:
        weights: Counter[float] = Counter()
        for frag in self.frags:
            weights[frag.size] += len(frag.text.strip())
        return weights.most_common(1)[0][0] if weights else 0.0


@dataclass
class _Line:
    """One printed line of a page, or one table row (which may span several printed lines)."""

    text: str
    size: float
    cells: list[str] | None = None
    columns: tuple[float, ...] = ()
    rows: int = 1  # printed lines consumed (a wrapped table row has more than one)
    lone: bool = False  # a one-row table-like line at the page edge: may be a running header or footer


def _has_images(page) -> bool:
    try:
        resources = page.get("/Resources")
        resources = resources.get_object() if resources is not None else {}
        xobjects = resources.get("/XObject")
        xobjects = xobjects.get_object() if xobjects is not None else {}
        return any(xobjects[name].get_object().get("/Subtype") == "/Image" for name in xobjects)
    except Exception:  # noqa: BLE001 - a damaged resource dictionary must not abort text extraction
        return False


def _page_rows(page) -> list[_Row]:
    """Return the visual rows of one page, top to bottom, fragments left to right."""
    frags: list[_Frag] = []

    def visitor(text, cm, tm, font_dict, font_size):  # noqa: ANN001 - pypdf callback signature
        if not text or not text.strip():
            return
        scale = abs(tm[3]) if tm and tm[3] else 1.0
        size = round(float(font_size or 0) * scale, 1)
        try:
            x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
            y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
            dev = float(font_size or 0) * math.hypot(tm[2] * cm[0] + tm[3] * cm[2], tm[2] * cm[1] + tm[3] * cm[3])
        except (TypeError, IndexError, ValueError):
            x, y, dev = 0.0, -1000.0 * (len(frags) + 1), float(font_size or 0) or 1.0
        if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(dev)):
            x, y, dev = 0.0, -1000.0 * (len(frags) + 1), float(font_size or 0) or 1.0
        dev = dev or 1.0
        for shift, chunk in enumerate(text.split("\n")):
            if chunk.strip():  # a newline inside one fragment puts the next chunk on its own row
                frags.append(_Frag(chunk, x, y - shift * dev * 1.2, size, dev))

    plain = page.extract_text(visitor_text=visitor) or ""
    ordered = sorted(frags, key=lambda frag: -frag.y)  # stable: equal baselines keep the stream order
    rows: list[_Row] = []
    reference: _Frag | None = None
    for frag in ordered:
        if reference is not None and abs(frag.y - reference.y) <= _ROW_TOLERANCE * max(frag.dev, reference.dev):
            rows[-1].frags.append(frag)
        else:
            rows.append(_Row([frag]))
            reference = frag
    for row in rows:
        row.frags.sort(key=lambda frag: frag.x)
    if not rows and plain.strip():  # visitor produced nothing usable: fall back to the plain text layer
        rows = [_Row([_Frag(" ".join(line.split()), 0.0, -1000.0 * index, 0.0, 1.0)])
                for index, line in enumerate((line for line in plain.splitlines() if line.strip()), start=1)]
    return rows


# ----------------------------------------------------------------------------- table geometry


def _gap(previous: _Frag, following: _Frag) -> float:
    """Estimated empty space between two fragments in font sizes (glyph widths are approximated)."""
    end = previous.x + len(previous.text.strip()) * _EST_CHAR_WIDTH * previous.dev
    return (following.x - end) / max(following.dev, 1.0)


def _find_anchors(pages_rows: list[list[_Row]]) -> list[float]:
    """Column starts: x positions at which a non-first fragment of a row begins in at least two rows.

    A start counts only if, in some row, the text before it is followed by a visible gap; a bold label followed
    by its text begins at the same x on every line but is never separated by a gap, so it is not a column.
    """
    observations: list[tuple[float, float, tuple[int, int]]] = []
    for page_index, rows in enumerate(pages_rows):
        for row_index, row in enumerate(rows):
            for index in range(1, len(row.frags)):
                observations.append((row.frags[index].x, _gap(row.frags[index - 1], row.frags[index]),
                                     (page_index, row_index)))
    observations.sort()
    anchors: list[float] = []
    cluster: list[tuple[float, float, tuple[int, int]]] = []

    def close() -> None:
        if len({key for _, _, key in cluster}) >= 2 and max(gap for _, gap, _ in cluster) >= _MIN_ANCHOR_GAP:
            anchors.append(sum(x for x, _, _ in cluster) / len(cluster))
        cluster.clear()

    for observation in observations:
        if cluster and observation[0] - cluster[-1][0] > _ANCHOR_TOLERANCE:
            close()
        cluster.append(observation)
    if cluster:
        close()
    return anchors


def _near(x: float, candidates) -> bool:
    return any(abs(x - candidate) <= _ANCHOR_TOLERANCE for candidate in candidates)


def _cluster(values) -> list[float]:
    result: list[list[float]] = []
    for value in sorted(values):
        if result and value - result[-1][-1] <= _ANCHOR_TOLERANCE:
            result[-1].append(value)
        else:
            result.append([value])
    return [min(group) for group in result]


def _column_of(x: float, columns: list[float]) -> int:
    index = 0
    for position, start in enumerate(columns):
        if start <= x + _ANCHOR_TOLERANCE:
            index = position
    return index


def _layout_page(rows: list[_Row], anchors: list[float]) -> tuple[list[_Line], bool]:
    """Turn the rows of a page into lines; returns (lines, text was read in several columns)."""
    tabular = [any(_near(frag.x, anchors) for frag in row.frags[1:]) for row in rows]
    lines: list[_Line] = []
    columned = False
    index = 0
    while index < len(rows):
        if not tabular[index]:
            lines.append(_Line(rows[index].text, rows[index].size))
            index += 1
            continue
        # a table region: tabular rows plus the close rows that only continue their cells
        groups: list[list[_Row]] = [[rows[index]]]
        starts = {rows[index].frags[0].x} | {frag.x for frag in rows[index].frags[1:] if _near(frag.x, anchors)}
        position = index + 1
        while position < len(rows):
            row, previous = rows[position], rows[position - 1]
            close = previous.y - row.y <= _WRAP_PITCH * row.dev
            fits = all(_near(frag.x, starts) for frag in row.frags)
            if tabular[position]:
                groups.append([row])
                starts |= {row.frags[0].x} | {frag.x for frag in row.frags[1:] if _near(frag.x, anchors)}
            elif fits and close:
                groups[-1].append(row)
            elif fits and not _near(row.frags[0].x, [group[0].frags[0].x for group in groups]):
                groups.append([row])  # a distant row that starts in a later column: a row with empty first cells
            else:
                break
            position += 1
        columns = _cluster(starts)
        if _looks_like_text_columns(groups):
            lines.extend(_read_by_columns(groups, columns))
            columned = True
        else:
            region_lines = [_table_line(group, columns) for group in groups]
            at_edge = index < 2 or position > len(rows) - 2
            if len(region_lines) == 1 and at_edge:
                region_lines[0].lone = True
            lines.extend(region_lines)
        index = position
    return lines, columned


def _cell_texts(group: list[_Row], columns: list[float]) -> list[str]:
    cells = [""] * len(columns)
    for row in group:
        parts: dict[int, str] = {}
        for frag in row.frags:
            column = _column_of(frag.x, columns)
            parts[column] = parts.get(column, "") + frag.text
        for column, text in parts.items():
            text = " ".join(text.split())
            if text:
                cells[column] = f"{cells[column]} {text}" if cells[column] else text
    return cells


def _table_line(group: list[_Row], columns: list[float]) -> _Line:
    cells = _cell_texts(group, columns)
    return _Line(" ".join(cell for cell in cells if cell), group[0].size, cells=cells, columns=tuple(columns),
                 rows=len(group))


def _looks_like_text_columns(groups: list[list[_Row]]) -> bool:
    """Prose set in columns: many rows, each one a run of long fragments, evenly spaced like body text."""
    if len(groups) < _MIN_PROSE_ROWS or any(len(group) != 1 for group in groups):
        return False
    rows = [group[0] for group in groups]
    long_rows = sum(1 for row in rows if all(len(frag.text.strip()) >= _PROSE_CELL_CHARS for frag in row.frags))
    pitch_ok = all(rows[i].y - rows[i + 1].y <= _WRAP_PITCH * rows[i + 1].dev for i in range(len(rows) - 1))
    return long_rows >= 0.7 * len(rows) and pitch_ok


def _read_by_columns(groups: list[list[_Row]], columns: list[float]) -> list[_Line]:
    out: list[_Line] = []
    for column in range(len(columns)):
        for group in groups:
            frags = [frag for frag in group[0].frags if _column_of(frag.x, columns) == column]
            if frags:
                row = _Row(frags)
                out.append(_Line(row.text, row.size))
    return out


# ----------------------------------------------------------------------------- document


@dataclass
class _Table:
    id: str
    columns: tuple[float, ...]
    headers: list[str]
    row_index: int = 0
    first_page: int = 1
    last_page: int = 1
    repeated_on: list[int] = field(default_factory=list)

    def align(self, columns: tuple[float, ...], cells: list[str]) -> list[str] | None:
        """Place the cells of a row on this table's columns; None if some column does not belong to the table."""
        aligned = [""] * len(self.columns)
        for column, cell in zip(columns, cells, strict=True):
            matches = [i for i, start in enumerate(self.columns) if abs(start - column) <= _ANCHOR_TOLERANCE]
            if not matches:
                return None
            aligned[matches[0]] = cell
        return aligned


def _norm_cells(cells: list[str]) -> list[str]:
    return [" ".join(cell.lower().split()) for cell in cells]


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
    pages_rows: list[list[_Row]] = []
    unreadable: list[int] = []
    for number in range(1, page_count + 1):
        try:
            rows = _page_rows(reader.pages[number - 1])
        except Exception as exc:  # noqa: BLE001 - page-level damage is reported, not fatal
            rows = []
            warnings.append(f"Страница {number}: ошибка извлечения текста ({type(exc).__name__}).")
        characters = sum(len(row.text) for row in rows)
        # A scanned page often still carries a short text footer or page number: do not mistake it for content.
        if characters < _MIN_PAGE_CHARS or (characters < _MIN_SCAN_PAGE_CHARS and _has_images(reader.pages[number - 1])):
            unreadable.append(number)
            rows = []
        pages_rows.append(rows)

    if len(unreadable) == page_count:
        raise NoExtractableText(
            "В PDF нет извлекаемого текста: похоже на скан или набор изображений. Проверка не выполнялась.",
            "Передайте текстовый PDF или Markdown. Распознавание изображений (OCR) агент не выполняет.",
        )
    complete = not unreadable and not warnings
    if unreadable:
        listed = ", ".join(map(str, unreadable))
        warnings.append(f"Нет извлекаемого текста на страницах: {listed}. Эти страницы не проверены.")

    anchors = _find_anchors(pages_rows)
    pages: list[list[_Line]] = []
    columned_pages: list[int] = []
    for number, rows in enumerate(pages_rows, start=1):
        lines, columned = _layout_page(rows, anchors)
        if columned:
            columned_pages.append(number)
        pages.append(lines)
    if columned_pages:
        listed = ", ".join(map(str, columned_pages))
        warnings.append(f"Страницы {listed}: текст набран в несколько колонок. Порядок чтения восстановлен по колонкам "
                        "(сверху вниз, слева направо) и не гарантирован; номера строк на этих страницах считаются в "
                        "принятом порядке чтения, а не по печатным строкам. Абзацы и цитаты через границу колонок "
                        "нужно сверить с оригиналом.")
        complete = False

    all_lines = [line for page in pages for line in page]
    garbage = sum(line.text.count("�") + len(re.findall(r"\(cid:\d+\)", line.text)) for line in all_lines)
    if garbage > max(5, sum(len(line.text) for line in all_lines) // 50):
        warnings.append("Текстовый слой PDF содержит нераспознанные символы: часть текста могла извлечься с ошибками.")
        complete = False

    sizes: Counter[float] = Counter()
    for line in all_lines:
        if line.size:
            sizes[line.size] += len(line.text)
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
    table: _Table | None = None
    tables: list[_Table] = []

    def flush() -> None:
        _flush(builder, paragraph, kind, marker, start_page, start_line, last_line, last_page)

    for page_number, lines in enumerate(numbered, start=1):
        for position, (line_number, line_end_number, line) in enumerate(lines):
            text, size = line.text, line.size
            if line.cells is not None:
                if paragraph:
                    flush()
                    paragraph, kind, marker = [], BlockKind.PARAGRAPH, None
                aligned = table.align(line.columns, line.cells) if table else None
                if table is None or aligned is None:
                    table = _Table(f"T{len(tables) + 1:02d}", line.columns, list(line.cells), first_page=page_number,
                                   last_page=page_number)
                    tables.append(table)
                    builder.add(BlockKind.TABLE_HEADER, " | ".join(line.cells), page=page_number,
                                line_start=line_number, line_end=line_end_number, table_id=table.id, row_index=0,
                                cells=list(line.cells))
                elif position == 0 and page_number != table.last_page and _norm_cells(aligned) == _norm_cells(table.headers):
                    table.repeated_on.append(page_number)  # the running header of a table that goes on
                    table.last_page = page_number
                else:
                    table.row_index += 1
                    table.last_page = page_number
                    builder.add(BlockKind.TABLE_ROW, " | ".join(aligned), page=page_number, line_start=line_number,
                                line_end=line_end_number, table_id=table.id, row_index=table.row_index,
                                cells=list(aligned), headers=list(table.headers))
                last_page, last_line = page_number, line_end_number
                continue
            table = None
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
            last_page, last_line = page_number, line_end_number
        # a table that does not reach the end of its page is closed by the next non-table line, not by the page break
    flush()
    if carried:
        warnings.append(f"Абзацев, разорванных границей страницы и склеенных при чтении: {carried}; их место указано "
                        "как диапазон страниц.")
    for item in tables:
        if item.repeated_on:
            listed = ", ".join(map(str, item.repeated_on))
            warnings.append(f"Таблица {item.id} продолжается на следующих страницах; повторяющаяся шапка на страницах "
                            f"{listed} распознана и не включена в текст как содержание.")
        elif item.last_page > item.first_page:
            warnings.append(f"Таблица {item.id} продолжается на странице {item.last_page}: строки объединены в одну "
                            "таблицу; у каждой строки указана её страница.")
    return builder.blocks, builder.sections, page_count, warnings, complete


_PAGE_NUMBER = re.compile(r"^(?:(?:стр\.?|страница|page|p\.)\s*)?[-–—]?\s*\d{1,4}\s*(?:(?:из|of|/)\s*\d{1,4})?\s*[-–—]?$",
                          re.IGNORECASE)


_OBLIGATION = re.compile(r"долж(?:ен|на|но|ны)\b|обязан\w*|не допускается|\bshall\b|\bmust\b|\brequired\b", re.IGNORECASE)
MAX_FURNITURE_CHARS = 40  # a longer line is content, however often it repeats
MIN_PAGES_FOR_REPETITION = 3  # two pages cannot show what "repeats": a repeated sentence may be content


def _drop_page_furniture(pages: list[list[_Line]]) -> tuple[list[list[tuple[int, int, _Line]]], list[str]]:
    """Number the lines of each page (1-based, as printed) and drop running headers, footers and page numbers.

    Returns (pages as (first line, last line, line) without furniture, the dropped lines). Only the first two and last
    two lines of a page are considered; table rows are never furniture, except a lone row at the page edge.
    A line is furniture if it is a bare number equal to its own page number («3», «стр. 3 из 9»); or, in documents of at
    least three pages with text, if it repeats verbatim at the top or bottom of at least half of those pages; or if it
    repeats with only its digits changed AND contains the number of its own page («Положение о лимитах — стр. 3»).
    A repetition-based line longer than 40 characters, or one that contains obligation wording, is content and is kept.
    """
    numbered: list[list[tuple[int, int, _Line]]] = []
    for lines in pages:
        counter = 1
        page_lines = []
        for line in lines:
            page_lines.append((counter, counter + line.rows - 1, line))
            counter += line.rows
        numbered.append(page_lines)
    with_text = [lines for lines in numbered if lines]
    if len(with_text) < 2:
        return numbered, []
    threshold = max(2, (len(with_text) + 1) // 2)
    repetition_allowed = len(with_text) >= MIN_PAGES_FOR_REPETITION

    def edges(lines):
        return {index for index in (0, 1, len(lines) - 2, len(lines) - 1)
                if 0 <= index < len(lines) and (lines[index][2].cells is None or lines[index][2].lone)}

    def norm(text: str) -> str:
        return " ".join(text.lower().split())

    def shape(text: str) -> str:
        return re.sub(r"\d+", "#", norm(text))

    exact: Counter[str] = Counter()
    shapes: Counter[str] = Counter()
    for lines in with_text:
        exact.update({norm(lines[index][2].text) for index in edges(lines)})
        shapes.update({shape(lines[index][2].text) for index in edges(lines)})
    cleaned = []
    dropped: list[str] = []
    for page_number, lines in enumerate(numbered, start=1):
        drop = set()
        for index in edges(lines):
            text = lines[index][2].text.strip()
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
