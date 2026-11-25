from __future__ import annotations

import pytest

from reqsentinel import errors
from reqsentinel.ingest import load_document
from reqsentinel.models import BlockKind

from .conftest import FIXTURES, make_pdf

MARKDOWN = """# Спецификация

Вводный абзац первой строкой.<BR>
Вторая строка после жёсткого переноса.

## Раздел А

* **R-1.** Первое требование.
* **R-2.** Второе требование
  с мягким переносом.

1. Шаг один.
2. Шаг два.

| Параметр | Тип |
| :--- | :--- |
| `amount` | integer |
| | |

```json
{"ok": true}
```

### Подраздел

Текст подраздела.
""".replace("<BR>", "  ")  # two trailing spaces = hard line break


def write(tmp_path, name: str, data: bytes | str):
    path = tmp_path / name
    path.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)
    return path


def test_markdown_structure_and_line_numbers(tmp_path):
    document = load_document(write(tmp_path, "spec.md", MARKDOWN))
    by_text = {block.text: block for block in document.blocks}
    assert document.format == "markdown" and document.line_count == 26

    first, second = by_text["Вводный абзац первой строкой."], by_text["Вторая строка после жёсткого переноса."]
    assert (first.line_start, first.line_end) == (3, 3) and (second.line_start, second.line_end) == (4, 4)

    wrapped = by_text["**R-2.** Второе требование с мягким переносом."]
    assert wrapped.kind is BlockKind.LIST_ITEM and (wrapped.line_start, wrapped.line_end) == (9, 10)
    assert by_text["Шаг два."].marker == "2." and by_text["**R-1.** Первое требование."].marker == "*"

    row = by_text["`amount` | integer"]
    assert row.kind is BlockKind.TABLE_ROW and row.headers == ["Параметр", "Тип"] and row.cells == ["`amount`", "integer"]
    assert row.line_start == 17 and row.table_id == "T01"

    code = by_text['{"ok": true}']
    assert code.kind is BlockKind.CODE and code.language == "json" and (code.line_start, code.line_end) == (20, 22)

    nested = by_text["Текст подраздела."]
    assert nested.section_path == ["Спецификация", "Раздел А", "Подраздел"]
    assert [section.level for section in document.sections] == [1, 2, 3]
    assert len({block.id for block in document.blocks}) == len(document.blocks)
    assert any(block.is_blank for block in document.blocks)  # the empty table row is kept and flagged


def test_fixture_is_parsed_deterministically():
    first = load_document(FIXTURES / "loyalty_cashback.md")
    second = load_document(FIXTURES / "loyalty_cashback.md")
    assert [block.model_dump() for block in first.blocks] == [block.model_dump() for block in second.blocks]
    assert first.sha256 == second.sha256 and len(first.sha256) == 64


def test_crlf_and_bom_do_not_shift_lines(tmp_path):
    document = load_document(write(tmp_path, "crlf.md", b"\xef\xbb\xbf# T\r\n\r\nPara one.\r\n"))
    assert [(block.text, block.line_start) for block in document.blocks] == [("T", 1), ("Para one.", 3)]


@pytest.mark.parametrize(
    ("name", "data", "expected"),
    [
        ("empty.md", b"", errors.EmptyDocument),
        ("blank.md", b"  \n\n\t\n", errors.EmptyDocument),
        ("only-rule.md", b"---\n\n| | |\n| - | - |\n| | |\n", errors.EmptyDocument),
        ("spec.docx", b"PK\x03\x04 not supported", errors.UnsupportedFormat),
        ("binary.md", b"\x00\x01\x02\x03binary\x00data", errors.CorruptedDocument),
        ("broken.pdf", b"this is not a pdf at all", errors.CorruptedDocument),
        ("truncated.pdf", b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\n", errors.CorruptedDocument),
        ("controls.md", bytes([1, 2, 3, 4]) + b" abc " + bytes([5, 6, 7, 8]) + b" def", errors.EncodingFailure),
        ("koi8.md", "Требование к системе".encode("koi8-r"), errors.EncodingFailure),
    ],
)
def test_bad_inputs_raise_typed_errors(tmp_path, name, data, expected):
    with pytest.raises(expected) as caught:
        load_document(write(tmp_path, name, data))
    assert caught.value.exit_code == errors.EXIT_INPUT
    assert caught.value.message and caught.value.hint  # Russian diagnostic plus what to do


def test_missing_file_and_directory(tmp_path):
    with pytest.raises(errors.InputNotFound):
        load_document(tmp_path / "nope.md")
    with pytest.raises(errors.InputNotFound):
        load_document(tmp_path)


def test_too_large_text_is_rejected(tmp_path):
    with pytest.raises(errors.InputTooLarge):
        load_document(write(tmp_path, "big.md", b"a " * (1024 * 1024 + 10)))


def test_utf16_without_bom_is_recognised(tmp_path):
    document = load_document(write(tmp_path, "utf16.md", "# Требования\n\nСистема должна хранить сумму.\n".encode("utf-16-le")))
    assert document.blocks[1].text == "Система должна хранить сумму."
    assert any("UTF-16" in warning for warning in document.warnings)


def test_cp1251_is_read_with_warning(tmp_path):
    document = load_document(write(tmp_path, "legacy.md", "# Требования\n\nСистема должна хранить сумму.\n".encode("cp1251")))
    assert document.blocks[1].text == "Система должна хранить сумму."
    assert any("Windows-1251" in warning for warning in document.warnings)


# ----------------------------------------------------------------------------- PDF


def test_pdf_pages_headings_and_lists():
    data = make_pdf([
        [("Payment limits", 18), ("The system shall store the monthly limit", 11), ("in minor units.", 11),
         ("- FR-1. Limit is between 1 and 100.", 11), ("- FR-2. Limit is an integer.", 11)],
        [("Interfaces", 18), ("GET /limits returns the limit.", 11)],
    ])
    import pathlib
    import tempfile

    with tempfile.TemporaryDirectory() as folder:
        path = pathlib.Path(folder) / "spec.pdf"
        path.write_bytes(data)
        document = load_document(path)
    assert document.format == "pdf" and document.pages == 2 and document.extraction_complete
    kinds = [(block.kind, block.page, block.text) for block in document.blocks]
    assert kinds[0] == (BlockKind.HEADING, 1, "Payment limits")
    assert (BlockKind.PARAGRAPH, 1, "The system shall store the monthly limit in minor units.") in kinds
    items = [block for block in document.blocks if block.kind is BlockKind.LIST_ITEM]
    assert [item.text for item in items] == ["FR-1. Limit is between 1 and 100.", "FR-2. Limit is an integer."]
    assert items[0].location() == "стр. 1, строка 4"
    second_page = [block for block in document.blocks if block.page == 2]
    assert second_page[0].kind is BlockKind.HEADING and second_page[1].section_path == ["Interfaces"]


def test_browser_printed_cyrillic_pdf_keeps_text_structure_and_pages():
    """tests/fixtures/loyalty_cashback.pdf is the synthetic Markdown fixture printed to PDF by a browser."""
    document = load_document(FIXTURES / "loyalty_cashback.pdf")
    assert document.format == "pdf" and document.pages == 1 and document.extraction_complete and not document.warnings
    headings = [block.text for block in document.blocks if block.kind is BlockKind.HEADING]
    assert headings == ["Кэшбэк за покупки по карте", "Цель", "Функциональные требования", "Нефункциональные требования",
                        "Критерии приёмки", "Согласование"]
    texts = {block.text: block for block in document.blocks}
    limit = texts["FR-3. Максимальный кэшбэк за календарный месяц составляет 5 000 ₸."]
    assert limit.page == 1 and limit.section_path == ["Кэшбэк за покупки по карте", "Функциональные требования"]
    assert limit.location().startswith("стр. 1, строка")
    assert any("Покупка на 10 000 ₸" in block.text and "Начислено 100 ₸ кэшбэка" in block.text for block in document.blocks)


def test_pdf_without_text_layer_is_not_analysed(tmp_path):
    with pytest.raises(errors.NoExtractableText) as caught:
        load_document(write(tmp_path, "scan.pdf", make_pdf([[], []])))
    assert "скан" in caught.value.message


def test_scanned_pdf_with_only_page_footers_is_not_analysed(tmp_path):
    scan = make_pdf([[("Page 1 of 2", 9)], [("Page 2 of 2", 9)]], scanned=True)
    with pytest.raises(errors.NoExtractableText):
        load_document(write(tmp_path, "scan-with-footers.pdf", scan))
    mixed = make_pdf([[("The system shall log every payment and keep the log for five years.", 11)], [("Page 2", 9)]], scanned=True)
    document = load_document(write(tmp_path, "mixed.pdf", mixed))
    assert not document.extraction_complete and any("страницах: 2" in warning for warning in document.warnings)


def test_labelled_lines_without_blank_lines_become_separate_blocks(tmp_path):
    source = "# Spec\n\nFR-1. The limit is stored.\nFR-2. The limit is shown\non the settings screen.\n**NFR-3:** Response within 2 s.\n"
    document = load_document(write(tmp_path, "tight.md", source))
    blocks = [(block.text, block.line_start, block.line_end) for block in document.blocks[1:]]
    assert blocks == [("FR-1. The limit is stored.", 3, 3), ("FR-2. The limit is shown on the settings screen.", 4, 5),
                      ("**NFR-3:** Response within 2 s.", 6, 6)]


def test_pdf_with_some_empty_pages_is_flagged_partial(tmp_path):
    document = load_document(write(tmp_path, "partial.pdf", make_pdf([[("The system shall log every payment.", 11)], []])))
    assert not document.extraction_complete
    assert any("страницах: 2" in warning for warning in document.warnings)


def test_password_protected_pdf(tmp_path):
    with pytest.raises(errors.ProtectedDocument):
        load_document(write(tmp_path, "locked.pdf", make_pdf([[("Secret requirement text here.", 11)]], password="s3cret")))


def test_pdf_content_with_wrong_extension_is_detected(tmp_path):
    document = load_document(write(tmp_path, "really-a-pdf.md", make_pdf([[("The system shall log every payment.", 11)]])))
    assert document.format == "pdf" and any("PDF" in warning for warning in document.warnings)


# ----------------------------------------------------------------------------- PDF page breaks (Milestone 2)


def _pdf_document(tmp_path, pages):
    path = tmp_path / "split.pdf"
    path.write_bytes(make_pdf(pages))
    return load_document(path)


def test_paragraph_cut_by_a_page_break_is_one_block_with_a_page_range(tmp_path):
    """Old behaviour: the two halves became two blocks, so a quote spanning the break could not be verified."""
    document = _pdf_document(tmp_path, [
        [("Card limits", 18), ("The daily withdrawal limit shall be reset at midnight", 11), ("Contoso Bank - page 1", 9)],
        [("Contoso Bank - page 2", 9), ("local time of the card holder.", 11), ("- CL-2. A blocked card has no limit.", 11)],
    ])
    texts = [block.text for block in document.blocks]
    assert "The daily withdrawal limit shall be reset at midnight local time of the card holder." in texts
    merged = next(block for block in document.blocks if block.text.startswith("The daily"))
    assert (merged.page, merged.page_end) == (1, 2) and merged.location() == "стр. 1, строка 2 — стр. 2, строка 2"
    assert not any("Contoso Bank" in text for text in texts)  # the running footer/header is not analysed
    assert any("склеенных" in warning for warning in document.warnings)
    assert any("Колонтитулы" in warning for warning in document.warnings)


def test_page_break_after_a_finished_sentence_or_before_a_heading_is_not_merged(tmp_path):
    document = _pdf_document(tmp_path, [
        [("Card limits", 18), ("The limit is stored per card.", 11), ("Total for March: 1 000", 11)],
        [("Interfaces", 18), ("requests are signed.", 11), ("Total for April: 2 000", 11)],
    ])
    texts = [block.text for block in document.blocks]
    assert "The limit is stored per card. Total for March: 1 000" not in texts
    assert "Total for March: 1 000" in " ".join(texts) and "Total for April: 2 000" in " ".join(texts)  # not furniture
    assert all(block.page_end is None for block in document.blocks)
