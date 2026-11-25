"""Document ingestion: validate the input file and turn it into the canonical `Document`."""
from __future__ import annotations

import hashlib
from pathlib import Path

from ..errors import (
    CorruptedDocument,
    EmptyDocument,
    EncodingFailure,
    InputNotFound,
    InputTooLarge,
    UnsupportedFormat,
)
from ..models import Document
from .markdown import parse_markdown
from .pdf import parse_pdf

MAX_TEXT_BYTES = 2 * 1024 * 1024
MAX_PDF_BYTES = 25 * 1024 * 1024
TEXT_EXTENSIONS = {".md", ".markdown", ".txt"}
PDF_EXTENSIONS = {".pdf"}
UTF16_BOMS = (bytes([0xFF, 0xFE]), bytes([0xFE, 0xFF]))
NUL = bytes([0])
REPLACEMENT_CHAR = chr(0xFFFD)


def _plausible(text: str, expect_known_script: bool = False) -> bool:
    """Decoded text looks like a document: no stray control characters.

    For encodings that are only guessed (UTF-16 without a byte-order mark) the letters must also be
    overwhelmingly Latin or Cyrillic — a wrong guess typically yields CJK or private-use characters.
    """
    visible = [char for char in text if not char.isspace()]
    if any(ord(char) < 32 or 0x7F <= ord(char) < 0xA0 or char == REPLACEMENT_CHAR for char in visible):
        return False
    if not expect_known_script:
        return True
    letters = [char for char in visible if char.isalpha()]
    known = sum(char.isascii() or 0x0400 <= ord(char) <= 0x04FF for char in letters)
    return bool(letters) and known / len(letters) >= 0.9


def _decode(data: bytes) -> tuple[str, list[str]]:
    hint = "Сохраните файл в кодировке UTF-8 и повторите запуск."
    if data.startswith(UTF16_BOMS):
        try:
            return data.decode("utf-16"), []
        except UnicodeDecodeError as exc:
            raise EncodingFailure("Файл помечен как UTF-16, но не декодируется.", hint) from exc
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = None
    if text is not None and _plausible(text):
        return text, []
    if len(data) % 2 == 0:
        for encoding in ("utf-16-le", "utf-16-be"):
            try:
                candidate = data.decode(encoding)
            except UnicodeDecodeError:
                continue
            if _plausible(candidate, expect_known_script=True):
                label = encoding.upper()
                return candidate, [f"Файл в кодировке {label} без метки порядка байтов: прочитан как {label}."]
    if NUL in data:
        raise CorruptedDocument(
            "Файл содержит двоичные данные и не является текстовым документом.",
            "Передайте Markdown (.md) в кодировке UTF-8 или текстовый PDF.",
        )
    if text is not None:
        raise EncodingFailure("Файл содержит управляющие символы и не читается как текст.", hint)
    try:
        candidate = data.decode("cp1251")
    except UnicodeDecodeError as exc:
        raise EncodingFailure("Не удалось определить кодировку файла.", hint) from exc
    cyrillic = [char for char in candidate if "а" <= char.lower() <= "я" or char in "ёЁ"]
    other_letters = sum(char.isalpha() and not char.isascii() for char in candidate) - len(cyrillic)
    lower = sum(char.islower() for char in cyrillic)
    # Real Russian text is mostly lower-case; KOI8-R or other encodings misread as Windows-1251 are not.
    if not _plausible(candidate) or not cyrillic or other_letters > len(cyrillic) * 0.05 or lower < len(cyrillic) * 0.6:
        raise EncodingFailure("Файл не в UTF-8, и надёжно определить его кодировку не удалось.", hint)
    return candidate, ["Файл не в UTF-8: прочитан как Windows-1251. Проверьте, что текст в отчёте читается корректно."]


def load_document(path: str | Path) -> Document:
    path = Path(path)
    if not path.exists():
        raise InputNotFound(f"Файл не найден: {path}", "Проверьте путь в параметре --input.")
    if not path.is_file():
        raise InputNotFound(f"Указанный путь не является файлом: {path}", "Передайте путь к файлу требований.")
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise InputNotFound(f"Файл не удалось прочитать: {path} ({exc.strerror or exc})", "Проверьте права доступа.") from exc

    extension = path.suffix.lower()
    looks_like_pdf = data[:1024].lstrip().startswith(b"%PDF-")
    if extension not in TEXT_EXTENSIONS | PDF_EXTENSIONS and not looks_like_pdf:
        raise UnsupportedFormat(
            f"Формат «{extension or 'без расширения'}» не поддерживается.",
            "Поддерживаются текстовый PDF (.pdf) и Markdown/текст (.md, .markdown, .txt).",
        )
    if not data.strip():
        raise EmptyDocument("Файл пуст.", "Передайте документ с требованиями.")
    is_pdf = looks_like_pdf or extension in PDF_EXTENSIONS
    if len(data) > (MAX_PDF_BYTES if is_pdf else MAX_TEXT_BYTES):
        limit = (MAX_PDF_BYTES if is_pdf else MAX_TEXT_BYTES) // (1024 * 1024)
        raise InputTooLarge(f"Файл слишком большой: {len(data) / 1048576:.1f} МБ при лимите {limit} МБ.",
                            "Разделите документ на части и проверьте их по отдельности.")

    warnings: list[str] = []
    pages = None
    line_count = None
    complete = True
    if is_pdf:
        if not looks_like_pdf:
            raise CorruptedDocument(
                "Файл имеет расширение .pdf, но не содержит заголовка PDF.",
                "Проверьте, что файл не повреждён и действительно является PDF.",
            )
        if extension not in PDF_EXTENSIONS:
            warnings.append(f"Расширение файла «{extension}», но содержимое — PDF: обработан как PDF.")
        blocks, sections, pages, pdf_warnings, complete = parse_pdf(data)
        warnings.extend(pdf_warnings)
        document_format = "pdf"
    else:
        text, decode_warnings = _decode(data)
        warnings.extend(decode_warnings)
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        line_count = text.count("\n") + (0 if text.endswith("\n") else 1)
        blocks, sections = parse_markdown(text)
        document_format = "markdown" if extension != ".txt" else "text"

    if not any(not block.is_blank for block in blocks):
        raise EmptyDocument("В документе нет текста, пригодного для проверки.", "Передайте документ с требованиями.")
    return Document(
        name=path.name,
        format=document_format,
        sha256=hashlib.sha256(data).hexdigest(),
        size_bytes=len(data),
        pages=pages,
        line_count=line_count,
        blocks=blocks,
        sections=sections,
        warnings=warnings,
        extraction_complete=complete,
    )
