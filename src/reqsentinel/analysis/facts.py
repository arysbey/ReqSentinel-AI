"""Deterministic facts extracted from the parsed document, each tied to a block and a character span.

Facts are not findings. They feed the relationship model, the focused LLM passes (as compact context),
the rule engine and the semantic checks (for example, an arithmetic check that a worked example agrees
with a stated rate). Every fact keeps (block_id, start, end) into the ORIGINAL block text.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from ..models import Block, BlockKind, Document

# --------------------------------------------------------------------------- numbers and units

_NUMBER = r"(?<![\w.,])(\d{1,3}(?:[   ]\d{3})+|\d+)(?:[.,](\d+))?(?![\w])"
NUMBER_RE = re.compile(_NUMBER)

# unit → (kind, currency or dimension). Order matters: longer alternatives first.
_UNITS: list[tuple[str, str, str]] = [
    (r"%|процент(?:а|ов)?|percent", "percent", "%"),
    (r"₸|тенге|тг\.?|KZT", "money_major", "KZT"),
    (r"тиын(?:а|ов|ах|ы|ам)?|tiyn", "money_minor", "KZT"),
    (r"₽|руб(?:лей|ля|ль|\.)?|RUB", "money_major", "RUB"),
    (r"коп(?:еек|ейки|ейка|\.)?", "money_minor", "RUB"),
    (r"\$|USD|долл(?:ар(?:ов|а)?)?", "money_major", "USD"),
    (r"цент(?:ов|а)?|cents?", "money_minor", "USD"),
    (r"€|EUR|евро", "money_major", "EUR"),
    (r"мс|ms|миллисекунд[аы]?", "duration", "ms"),
    (r"сек(?:унд[аыу]?)?|seconds?|sec|s(?=\b)", "duration", "s"),
    (r"мин(?:ут[аыу]?)?|minutes?|min", "duration", "min"),
    (r"час(?:а|ов)?|hours?|ч(?=\b)", "duration", "h"),
    (r"дн(?:ей|я)|день|суток|сутки|days?", "duration", "d"),
    (r"месяц(?:а|ев)?|months?", "duration", "month"),
]
_UNIT_RE = re.compile(r"\s?(" + "|".join(f"(?:{pattern})" for pattern, _, _ in _UNITS) + r")", re.IGNORECASE)
_CURRENCY_PREFIX = re.compile(r"(\$|€|₸|USD|EUR|KZT|RUB)\s?$", re.IGNORECASE)


def _unit_of(token: str) -> tuple[str, str] | None:
    for pattern, kind, unit in _UNITS:
        if re.fullmatch(pattern, token, re.IGNORECASE):
            return kind, unit
    return None


def parse_number(integer: str, fraction: str | None) -> Decimal | None:
    try:
        return Decimal(re.sub(r"[   ]", "", integer) + (f".{fraction}" if fraction else ""))
    except InvalidOperation:
        return None


@dataclass(frozen=True)
class Quantity:
    block_id: str
    start: int
    end: int
    value: Decimal
    kind: str  # percent | money_major | money_minor | duration | plain
    unit: str | None  # "%", currency code, or duration unit


def quantities(block: Block) -> list[Quantity]:
    text = block.text
    found: list[Quantity] = []
    for match in NUMBER_RE.finditer(text):
        value = parse_number(match.group(1), match.group(2))
        if value is None:
            continue
        start, end = match.span()
        kind, unit = "plain", None
        after = _UNIT_RE.match(text, end)
        if after:
            resolved = _unit_of(after.group(1))
            if resolved:
                kind, unit = resolved
                end = after.end()
        if kind == "plain":
            before = _CURRENCY_PREFIX.search(text[max(0, start - 5):start])
            if before:
                resolved = _unit_of(before.group(1))
                if resolved:
                    kind, unit = resolved
                    start = start - (len(text[max(0, start - 5):start]) - before.start())
        found.append(Quantity(block.id, start, end, value, kind, unit))
    return found


# --------------------------------------------------------------------------- ranges

_RANGE_PATTERNS = [
    re.compile(r"(?:от|from|between)\s+(?P<lo>" + _NUMBER + r")[^\d\n]{0,12}?\s+(?:до|to|and)\s+(?P<hi>" + _NUMBER + r")", re.IGNORECASE),
    re.compile(r"(?P<lo>" + _NUMBER + r")\s?(?:[–—-]|\.\.)\s?(?P<hi>" + _NUMBER + r")"),
]


@dataclass(frozen=True)
class Range:
    block_id: str
    start: int
    end: int
    low: Decimal
    high: Decimal
    kind: str
    unit: str | None


def ranges(block: Block) -> list[Range]:
    text = block.text
    found: list[Range] = []
    numbers = quantities(block)
    for pattern in _RANGE_PATTERNS:
        for match in pattern.finditer(text):
            groups = match.groups()  # (lo, lo_int, lo_frac, hi, hi_int, hi_frac)
            lo = parse_number(groups[1], groups[2])
            hi = parse_number(groups[4], groups[5])
            if lo is None or hi is None or lo >= hi:
                continue
            unit_kind = [q for q in numbers if match.start() <= q.start < match.end() + 12 and q.kind != "plain"]
            kind, unit = (unit_kind[-1].kind, unit_kind[-1].unit) if unit_kind else ("plain", None)
            if any(r.start <= match.start() < r.end for r in found):
                continue
            found.append(Range(block.id, match.start(), match.end(), lo, hi, kind, unit))
    return found


# --------------------------------------------------------------------------- identifiers and references

LABEL_RE = re.compile(r"(?<![\w-])([A-ZА-ЯЁ]{1,6}(?:-[A-ZА-ЯЁ]{1,6})?-\d{1,4}(?:\.\d{1,3})*)(?![\w-])")
_DEFINITION_HEAD = re.compile(r"^\s*[*_`]{0,2}\s*([A-ZА-ЯЁ]{1,6}(?:-[A-ZА-ЯЁ]{1,6})?-\d{1,4}(?:\.\d{1,3})*)\s*[*_`]{0,2}\s*[.:)\]—–-]")


@dataclass(frozen=True)
class Label:
    block_id: str
    start: int
    end: int
    label: str
    role: str  # definition | reference


def labels(block: Block) -> list[Label]:
    found: list[Label] = []
    definition = None
    if block.kind in (BlockKind.LIST_ITEM, BlockKind.PARAGRAPH, BlockKind.HEADING):
        head = _DEFINITION_HEAD.match(block.text)
        if head:
            definition = head.span(1)
    elif block.kind is BlockKind.TABLE_ROW and block.cells:
        first = re.sub(r"[*_`]", "", block.cells[0]).strip()
        if LABEL_RE.fullmatch(first):
            position = block.text.find(first)
            definition = (position, position + len(first)) if position >= 0 else None
    for match in LABEL_RE.finditer(block.text):
        role = "definition" if definition and match.span(1) == definition else "reference"
        found.append(Label(block.id, match.start(1), match.end(1), match.group(1), role))
    return found


# --------------------------------------------------------------------------- HTTP / API facts

HTTP_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")
_METHOD_PATH = re.compile(r"\b(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+`?(/[\w\-/{}.:]*)")
_METHOD_CELL = re.compile(r"^(?:\*\*)?\s*(?:REST\s*type|HTTP\s*method|Method|Метод|Тип\s*запроса)\s*(?:\*\*)?$", re.IGNORECASE)
_CURL = re.compile(r"\bcurl\b(?P<args>[^\n`]*)", re.IGNORECASE)
_PATH = re.compile(r"(/[A-Za-z][\w\-]*(?:/[\w\-{}.:]+)+|/[A-Za-z][\w\-]+(?=[`\s\"'?]))")
STATUS_RE = re.compile(r"(?<![\w.,])([2-5]\d\d)(?!\w)(?![.,]\d)")


@dataclass(frozen=True)
class MethodFact:
    block_id: str
    start: int
    end: int
    method: str
    path: str | None
    source: str  # declared | curl | method_path


def method_facts(block: Block) -> list[MethodFact]:
    found: list[MethodFact] = []
    text = block.text
    for match in _METHOD_PATH.finditer(text):
        found.append(MethodFact(block.id, match.start(1), match.end(1), match.group(1), match.group(2), "method_path"))
    if block.kind is BlockKind.TABLE_ROW and block.cells and len(block.cells) >= 2 and _METHOD_CELL.match(block.cells[0].strip()):
        value = re.sub(r"[*_`]", "", block.cells[1]).strip().upper()
        if value in HTTP_METHODS:
            position = text.upper().rfind(value)
            found.append(MethodFact(block.id, position, position + len(value), value, None, "declared"))
    for match in _CURL.finditer(text):
        args = match.group("args")
        method = "GET"
        explicit = re.search(r"(?:-X|--request)\s+([A-Z]+)", args)
        if explicit:
            method = explicit.group(1).upper()
        elif re.search(r"(?:^|\s)(?:-G|--get)\b", args):
            method = "GET"
        elif re.search(r"(?:^|\s)(?:-d|--data(?:-raw|-binary|-urlencode)?|-F|--form)\b", args):
            method = "POST"  # curl sends POST when data is given without -G
        path = _PATH.search(args)
        found.append(MethodFact(block.id, match.start(), match.start() + 4, method, path.group(1) if path else None, "curl"))
    return found


@dataclass(frozen=True)
class FieldFact:
    name: str
    block_id: str
    table_id: str | None
    type_name: str | None
    constraint: str | None
    section: str


_FIELD_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\-]{0,63}$")
_PARAM_HEADER = re.compile(r"^(parameter|param|параметр|поле|field|name|имя|атрибут|attribute)$", re.IGNORECASE)
_TYPE_HEADER = re.compile(r"^(format|type|тип|формат|data\s*type)$", re.IGNORECASE)
_LOGIC_HEADER = re.compile(r"^(logic|логика|constraints?|ограничени[ея]|values?|значени[ея]|допустимые значения)$", re.IGNORECASE)


def _plain(cell: str) -> str:
    return re.sub(r"[*_`]", "", cell).strip()


def field_facts(document: Document) -> list[FieldFact]:
    found: list[FieldFact] = []
    for block in document.blocks:
        if block.kind is not BlockKind.TABLE_ROW or not block.cells or not block.headers:
            continue
        headers = [_plain(header) for header in block.headers]
        if not headers or not _PARAM_HEADER.match(headers[0]):
            continue
        name = _plain(block.cells[0])
        if not _FIELD_NAME.match(name):
            continue
        type_index = next((i for i, header in enumerate(headers) if _TYPE_HEADER.match(header)), None)
        logic_index = next((i for i, header in enumerate(headers) if _LOGIC_HEADER.match(header)), None)
        type_name = _plain(block.cells[type_index]).lower() if type_index is not None and type_index < len(block.cells) else None
        constraint = _plain(block.cells[logic_index]) if logic_index is not None and logic_index < len(block.cells) else None
        found.append(FieldFact(name, block.id, block.table_id, type_name or None, constraint or None,
                               " / ".join(block.section_path)))
    return found


# --------------------------------------------------------------------------- time, frequency, states

_TEMPORAL = re.compile(
    r"(календарн\w+ (?:месяц|день|недел\w*|год)\w*|по дате [\w ]{3,40}?(?=[,.;]|$)|в (?:день|месяц) [\w ]{3,30}?(?=[,.;]|$)"
    r"|по (?:времени|часовому поясу) [\w ]{2,30}?(?=[,.;]|$)|\bв [А-ЯЁ][а-яё]+е\b(?= ?[,.;])|UTC[+-]?\d*|GMT[+-]?\d*"
    r"|в течение [\w ]{2,25}?(?=[,.;]|$)|не позднее [\w ]{2,40}?(?=[,.;]|$)|calendar (?:month|day|week|year)"
    r"|by (?:the )?(?:date|time) of [\w ]{3,40}?(?=[,.;]|$)|within \d+ \w+)", re.IGNORECASE)
_FREQUENCY = re.compile(
    r"(не (?:чаще|более) (?:одного|\d+|двух|трёх|трех) [^.;\n]{0,40}?(?:в|за) [^.;\n]{2,30}?(?=[,.;]|$)"
    r"|максимум (?:один|одно|одна|\d+) [^.;\n]{0,40}?(?:в|за) [^.;\n]{2,30}?(?=[,.;]|$)"
    r"|(?:один|одно|одна|\d+) раз(?:а)? (?:в|за) [^.;\n]{2,30}?(?=[,.;]|$)|at most (?:once|\w+ times?) (?:per|a|in) [\w ]{2,20}"
    r"|once per [\w ]{2,20}|no more than \w+ (?:times? )?(?:per|a) [\w ]{2,20})", re.IGNORECASE)


@dataclass(frozen=True)
class TextFact:
    block_id: str
    start: int
    end: int
    kind: str  # temporal | frequency
    text: str


def text_facts(block: Block) -> list[TextFact]:
    found = [TextFact(block.id, m.start(), m.end(), "temporal", m.group(0)) for m in _TEMPORAL.finditer(block.text)]
    found += [TextFact(block.id, m.start(), m.end(), "frequency", m.group(0)) for m in _FREQUENCY.finditer(block.text)]
    return found


# A state name is either a code in capitals (ACTIVE, ЗАКРЫТ) or a name in quotes («Ожидает оплаты», `closed`).
# Ordinary words are never states: «из списка в таблицу» is not a transition. Each state has two groups (quoted, code).
_STATE = r"(?:[«\"“`']([^»\"”`'\n]{2,30})[»\"”`']|(?<![\w-])([A-ZА-ЯЁ][A-ZА-ЯЁ_]{2,30})(?![\w-]))"
_TRANSITION = re.compile(r"(?i:\b(?:из|from))\s+(?i:(?:статуса|состояния|status|state)\s+)?" + _STATE +
                         r"\s+(?i:(?:в|to|into))\s+(?i:(?:статус|состояние|status|state)\s+)?" + _STATE)
_ARROW = re.compile(_STATE + r"\s*(?:→|->|=>)\s*" + _STATE)
_NEGATION = re.compile(r"\b(не может|не допускается|запрещ\w+|нельзя|невозможн\w*|не переходит|cannot|must not|is not allowed|never)\b",
                       re.IGNORECASE)
_FINAL = r"(?i:\b(?:конечн\w+|финальн\w+|терминальн\w+|final|terminal)\b)"
_TERMINAL = re.compile(_STATE + r"[^.;\n]{0,40}?" + _FINAL)
_TERMINAL_AFTER = re.compile(_FINAL + r"\s+(?i:(?:статус|состояние|status|state)\w*)\s*[—–:-]?\s*" + _STATE)


def _state(match: re.Match, index: int) -> str:
    """The state name of the `index`-th state in a match (quoted or code form), normalised to capitals."""
    return (match.group(2 * index + 1) or match.group(2 * index + 2)).strip().upper()


@dataclass(frozen=True)
class Transition:
    block_id: str
    start: int
    end: int
    source: str
    target: str | None  # None for a terminal-state statement
    polarity: str  # allowed | forbidden | terminal


def _sentence_bounds(text: str, position: int) -> tuple[int, int]:
    begin = max(text.rfind(".", 0, position), text.rfind(";", 0, position), text.rfind("\n", 0, position)) + 1
    ends = [index for index in (text.find(".", position), text.find(";", position), text.find("\n", position)) if index >= 0]
    return begin, (min(ends) if ends else len(text))


def transitions(block: Block) -> list[Transition]:
    found: list[Transition] = []
    text = block.text
    for pattern in (_TRANSITION, _ARROW):
        for match in pattern.finditer(text):
            begin, end = _sentence_bounds(text, match.start())
            negated = bool(_NEGATION.search(text[begin:end]))
            found.append(Transition(block.id, match.start(), match.end(), _state(match, 0), _state(match, 1),
                                    "forbidden" if negated else "allowed"))
    for pattern in (_TERMINAL, _TERMINAL_AFTER):
        for match in pattern.finditer(text):
            state = _state(match, 0)
            if state in {"СТАТУС", "STATUS", "STATE", "СОСТОЯНИЕ"}:
                continue
            found.append(Transition(block.id, match.start(), match.end(), state, None, "terminal"))
    return found


# --------------------------------------------------------------------------- the fact base


@dataclass
class DocumentFacts:
    quantities: list[Quantity] = field(default_factory=list)
    ranges: list[Range] = field(default_factory=list)
    labels: list[Label] = field(default_factory=list)
    methods: list[MethodFact] = field(default_factory=list)
    fields: list[FieldFact] = field(default_factory=list)
    text: list[TextFact] = field(default_factory=list)
    transitions: list[Transition] = field(default_factory=list)
    status_codes: list[tuple[str, int, int, int]] = field(default_factory=list)  # (block_id, code, start, end)

    def by_block(self, block_id: str) -> dict[str, list]:
        return {
            "quantities": [fact for fact in self.quantities if fact.block_id == block_id],
            "ranges": [fact for fact in self.ranges if fact.block_id == block_id],
            "text": [fact for fact in self.text if fact.block_id == block_id],
            "transitions": [fact for fact in self.transitions if fact.block_id == block_id],
            "methods": [fact for fact in self.methods if fact.block_id == block_id],
        }

    @property
    def has_api(self) -> bool:
        return bool(self.methods) or len({code for _, code, _, _ in self.status_codes}) >= 2 or bool(self.fields)


_API_CONTEXT = re.compile(r"\b(HTTP|REST|API|статус|status|код(?:ы)? ответа|response|ответ)\b", re.IGNORECASE)


def collect(document: Document) -> DocumentFacts:
    facts = DocumentFacts()
    for block in document.blocks:
        facts.quantities += quantities(block)
        facts.ranges += ranges(block)
        facts.labels += labels(block)
        facts.methods += method_facts(block)
        facts.text += text_facts(block)
        facts.transitions += transitions(block)
        context = block.text + " " + " ".join(block.section_path)
        if _API_CONTEXT.search(context) or block.kind is BlockKind.HEADING:
            for match in STATUS_RE.finditer(block.text):
                facts.status_codes.append((block.id, int(match.group(1)), match.start(1), match.end(1)))
    facts.fields = field_facts(document)
    return facts
