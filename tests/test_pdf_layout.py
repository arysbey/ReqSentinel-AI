"""PDF layout recovery: tables, wrapped cells, repeated headers, columns, page breaks, damaged pages.

The PDFs are generated here with reportlab from invented, neutral content (no real document is used). Without a
system font that has Cyrillic glyphs the whole module is skipped, as the PDF report is.
"""
from __future__ import annotations

import io
from collections import Counter

import pytest

from reqsentinel.errors import OutputError
from reqsentinel.ingest import load_document
from reqsentinel.models import BlockKind

pytest.importorskip("reportlab")
from reportlab.pdfgen import canvas  # noqa: E402

from reqsentinel.report.pdf import load_fonts  # noqa: E402

try:
    FONT = load_fonts().regular
except OutputError as exc:  # pragma: no cover - depends on the machine
    pytest.skip(f"no system font with Cyrillic glyphs for reportlab: {exc.message}", allow_module_level=True)

TOP = 780
SIZE = 10
LEADING = 13  # distance between wrapped lines of one cell; rows are separated by more


def make_layout_pdf(pages) -> bytes:
    """`pages` is a list of callables `draw(canvas)`; a page with no callable content stays blank."""
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(595, 842))
    for draw in pages:
        pdf.setFont(FONT, SIZE)
        if draw:
            draw(pdf)
        pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def text(pdf, x, y, value, size=SIZE):
    pdf.setFont(FONT, size)
    pdf.drawString(x, y, value)


def table(pdf, top, columns, rows, pitch=26):
    """Draw rows of cells; a cell may be a list of lines (a wrapped cell). Returns the y below the table."""
    y = top
    for row in rows:
        depth = 1
        for x, cell in zip(columns, row, strict=True):
            lines = cell if isinstance(cell, list) else [cell]
            depth = max(depth, len(lines))
            for offset, line in enumerate(lines):
                if line:
                    text(pdf, x, y - offset * LEADING, line)
        y -= pitch + (depth - 1) * LEADING
    return y


def load(tmp_path, pages, name="layout.pdf"):
    path = tmp_path / name
    path.write_bytes(make_layout_pdf(pages))
    return load_document(path), path


def characters(value: str) -> Counter:
    return Counter(char for char in value if not char.isspace() and char != "|")


def source_characters(path) -> Counter:
    from pypdf import PdfReader

    return characters("".join(page.extract_text() for page in PdfReader(str(path)).pages))


def block_characters(document) -> Counter:
    return characters("".join(block.text for block in document.blocks))


API_COLUMNS = (50, 140, 200, 300)
API_HEADER = ["Параметр", "Тип", "Обязательность", "Описание"]


def test_cyrillic_and_money_amounts_survive_extraction(tmp_path):
    def page(pdf):
        text(pdf, 50, TOP, "Лимиты перевода", 16)
        text(pdf, 50, TOP - 30, "Разовый перевод не превышает 1 000 ₸ для новых клиентов.")
        text(pdf, 50, TOP - 45, "Суточный лимит составляет 50 000,00 KZT на одного клиента.")

    document, path = load(tmp_path, [page])
    texts = [block.text for block in document.blocks]
    assert "Разовый перевод не превышает 1 000 ₸ для новых клиентов." in texts
    assert "Суточный лимит составляет 50 000,00 KZT на одного клиента." in texts
    assert document.extraction_complete and not document.warnings
    assert block_characters(document) == source_characters(path)


def test_api_contract_table_becomes_header_and_rows_with_cells(tmp_path):
    def page(pdf):
        text(pdf, 50, TOP, "Контракт метода", 16)
        table(pdf, TOP - 40, API_COLUMNS, [
            API_HEADER,
            ["amount", "number", "да", "Сумма в тенге"],
            ["note", "string", "", "Комментарий к переводу"],
            ["currency", "string", "да", "Код валюты, KZT"],
        ])

    document, path = load(tmp_path, [page])
    tables = [block for block in document.blocks if block.table_id]
    assert [block.kind for block in tables] == [BlockKind.TABLE_HEADER] + [BlockKind.TABLE_ROW] * 3
    header, first, second, third = tables
    assert header.cells == API_HEADER and header.text == "Параметр | Тип | Обязательность | Описание"
    assert first.cells == ["amount", "number", "да", "Сумма в тенге"] and first.headers == API_HEADER
    assert second.cells == ["note", "string", "", "Комментарий к переводу"]  # an empty cell stays in its column
    assert third.text == "currency | string | да | Код валюты, KZT"
    assert [block.row_index for block in tables] == [0, 1, 2, 3]
    assert {block.table_id for block in tables} == {"T01"}
    assert first.section_path == ["Контракт метода"] and first.page == 1
    assert (header.line_start, first.line_start, third.line_start) == (2, 3, 5)  # printed line numbers of the page
    assert document.extraction_complete and not document.warnings
    assert block_characters(document) == source_characters(path)


def test_repeated_table_header_is_recognised_not_duplicated_and_disclosed(tmp_path):
    rows_one = [["amount", "number", "да", "Сумма в тенге"], ["currency", "string", "да", "Код валюты"]]
    rows_two = [["note", "string", "нет", "Комментарий"], ["channel", "string", "нет", "Канал выпуска"]]

    def first(pdf):
        text(pdf, 50, TOP, "Параметры запроса", 16)
        table(pdf, TOP - 40, API_COLUMNS, [API_HEADER, *rows_one])

    def second(pdf):
        table(pdf, TOP, API_COLUMNS, [API_HEADER, *rows_two])

    document, _ = load(tmp_path, [first, second])
    tables = [block for block in document.blocks if block.table_id]
    assert [block.kind for block in tables].count(BlockKind.TABLE_HEADER) == 1
    assert [block.cells[0] for block in tables if block.kind is BlockKind.TABLE_ROW] == ["amount", "currency", "note", "channel"]
    assert [block.row_index for block in tables] == [0, 1, 2, 3, 4]
    assert [block.page for block in tables] == [1, 1, 1, 2, 2]
    assert not any("Параметр |" in block.text for block in document.blocks if block.page == 2)
    assert any("шапка" in warning and "страницах 2" in warning for warning in document.warnings)


def test_table_continued_on_the_next_page_keeps_one_table_and_the_right_pages(tmp_path):
    def first(pdf):
        text(pdf, 50, TOP, "Параметры запроса", 16)
        table(pdf, TOP - 40, API_COLUMNS, [API_HEADER, ["amount", "number", "да", "Сумма в тенге"]])

    def second(pdf):
        table(pdf, TOP, API_COLUMNS, [["currency", "string", "да", "Код валюты"], ["note", "string", "нет", "Комментарий"]])

    document, path = load(tmp_path, [first, second])
    tables = [block for block in document.blocks if block.table_id]
    assert [block.kind for block in tables] == [BlockKind.TABLE_HEADER, BlockKind.TABLE_ROW, BlockKind.TABLE_ROW,
                                                BlockKind.TABLE_ROW]
    assert {block.table_id for block in tables} == {"T01"}
    assert [(block.cells[0], block.page, block.line_start) for block in tables[1:]] == [
        ("amount", 1, 3), ("currency", 2, 1), ("note", 2, 2)]
    assert tables[2].headers == API_HEADER  # a continued row still knows its header
    assert any("продолжается на странице 2" in warning for warning in document.warnings)
    assert block_characters(document) == source_characters(path)


def test_wrapped_cell_lines_are_joined_inside_the_cell_not_into_a_paragraph(tmp_path):
    def page(pdf):
        text(pdf, 50, TOP, "Состав ответа", 16)
        table(pdf, TOP - 40, API_COLUMNS, [
            API_HEADER,
            ["status", "string", "да", ["Состояние перевода:", "принят, отклонён", "или исполнен"]],
            ["id", "string", "да", "Идентификатор операции"],
        ])

    document, path = load(tmp_path, [page])
    rows = [block for block in document.blocks if block.kind is BlockKind.TABLE_ROW]
    assert [row.cells for row in rows] == [
        ["status", "string", "да", "Состояние перевода: принят, отклонён или исполнен"],
        ["id", "string", "да", "Идентификатор операции"],
    ]
    assert (rows[0].line_start, rows[0].line_end, rows[1].line_start) == (3, 5, 6)  # the wrapped row spans three lines
    assert not any(block.kind is BlockKind.PARAGRAPH and "принят" in block.text for block in document.blocks)
    assert block_characters(document) == source_characters(path)


def test_text_set_in_two_columns_is_read_by_column_and_disclosed(tmp_path):
    left = ["Система должна принимать платёж только в рабочее", "время банка и сохранять его в журнале",
            "операций до подтверждения от процессинга.", "Отклонённый платёж не создаёт проводок и не",
            "изменяет остаток на счёте клиента вообще."]
    right = ["Клиент получает уведомление о результате в", "течение минуты после завершения операции",
             "и может открыть чек в истории платежей.", "Чек хранится в личном кабинете не менее",
             "пяти лет с даты выполнения платежа."]

    def page(pdf):
        text(pdf, 50, TOP, "Правила платежей", 16)
        for index, (one, two) in enumerate(zip(left, right, strict=True)):
            text(pdf, 50, TOP - 35 - index * 14, one)
            text(pdf, 310, TOP - 35 - index * 14, two)

    document, path = load(tmp_path, [page])
    body = [block.text for block in document.blocks if block.kind is BlockKind.PARAGRAPH]
    joined = " ".join(body)
    assert joined == " ".join(left) + " " + " ".join(right)  # the whole left column, then the right one
    assert body[0].startswith(left[0]) and body[-1].endswith(right[-1])
    assert max(i for i, t in enumerate(body) if left[-1] in t) < min(i for i, t in enumerate(body) if right[0] in t)
    assert not any(one in block.text and two in block.text for block in document.blocks for one in left for two in right)
    assert not document.extraction_complete
    assert any("колонок" in warning and "не гарантирован" in warning for warning in document.warnings)
    assert block_characters(document) == source_characters(path)


def test_paragraph_cut_by_the_page_boundary_is_one_block_across_pages(tmp_path):
    def first(pdf):
        text(pdf, 50, TOP, "Хранение данных", 16)
        text(pdf, 50, TOP - 30, "Система должна хранить журнал операций не менее")

    def second(pdf):
        text(pdf, 50, TOP, "пяти лет после закрытия счёта клиента.")
        text(pdf, 50, TOP - 30, "Журнал доступен только администратору.")

    document, _ = load(tmp_path, [first, second])
    merged = next(block for block in document.blocks if block.text.startswith("Система должна"))
    assert merged.text == "Система должна хранить журнал операций не менее пяти лет после закрытия счёта клиента."
    assert (merged.page, merged.page_end, merged.line_start, merged.line_end) == (1, 2, 2, 1)
    assert any("склеенных" in warning for warning in document.warnings)


def test_blank_page_is_reported_and_the_pages_after_it_are_still_read(tmp_path):
    def one(pdf):
        text(pdf, 50, TOP, "Первое требование: система хранит журнал платежей.")

    def three(pdf):
        text(pdf, 50, TOP, "Третье требование: система показывает остаток счёта.")

    document, _ = load(tmp_path, [one, None, three])
    assert document.pages == 3 and not document.extraction_complete
    assert any("страницах: 2" in warning for warning in document.warnings)
    assert [block.page for block in document.blocks] == [1, 3]


def test_page_with_a_damaged_content_stream_does_not_stop_the_other_pages(tmp_path):
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import DecodedStreamObject, NameObject

    def one(pdf):
        text(pdf, 50, TOP, "Первое требование: система хранит журнал платежей.")

    def two(pdf):
        text(pdf, 50, TOP, "Второе требование: система хранит журнал входов.")

    def three(pdf):
        text(pdf, 50, TOP, "Третье требование: система показывает остаток счёта.")

    reader = PdfReader(io.BytesIO(make_layout_pdf([one, two, three])))
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)
    broken = DecodedStreamObject()
    broken.set_data(b"BT /F9 -x Tf [[( Tj << >> ET ) ) ] TJ q Q Q Q 1 0 0 Tm (unfinished")
    writer.pages[1][NameObject("/Contents")] = writer._add_object(broken)
    buffer = io.BytesIO()
    writer.write(buffer)
    path = tmp_path / "damaged.pdf"
    path.write_bytes(buffer.getvalue())

    document = load_document(path)
    pages_with_text = {block.page for block in document.blocks}
    assert {1, 3} <= pages_with_text and 2 not in pages_with_text
    assert not document.extraction_complete
    assert any("2" in warning for warning in document.warnings)  # the damaged page is named


def test_running_header_with_text_at_both_edges_is_not_turned_into_a_table(tmp_path):
    def make(number):
        def page(pdf):
            text(pdf, 50, 815, "Реестр требований")
            text(pdf, 450, 815, f"Версия 1.{number}")
            text(pdf, 50, TOP, f"Раздел {number}", 16)
            text(pdf, 50, TOP - 30, f"Система должна выполнять операцию {number} за одну секунду.")
        return page

    document, _ = load(tmp_path, [make(1), make(2), make(3)])
    assert not any(block.table_id for block in document.blocks)
    assert not any("Реестр требований" in block.text for block in document.blocks)


def test_label_followed_by_its_text_is_not_split_into_cells(tmp_path):
    def page(pdf):
        text(pdf, 50, TOP, "Требования", 16)
        for index in range(1, 4):  # same label width, same text start on every line, no gap between them
            text(pdf, 50, TOP - 25 - index * 15, f"FR-{index}.")
            text(pdf, 50 + 26, TOP - 25 - index * 15, f"Система обрабатывает запрос номер {index} за секунду.")

    document, _ = load(tmp_path, [page])
    assert not any(block.table_id for block in document.blocks)
    assert [block.text for block in document.blocks][1] == "FR-1.Система обрабатывает запрос номер 1 за секунду."
