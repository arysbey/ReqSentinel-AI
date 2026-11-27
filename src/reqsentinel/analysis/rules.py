"""Deterministic rules over the fact base.

Two kinds of output:
- `RuleCandidate` — a possible defect. `mechanical=True` means the claim is proven by code alone (a duplicate
  identifier, a status code written with another code's reason phrase); such candidates skip the LLM critic.
  All other candidates (including unresolved references and empty sections: an id may be defined in a form the
  parser does not see, a figure has no text) are heuristics and go to the critic.
- `Relation` — a checked relation between places of the document (for example "the worked example agrees
  with the stated rate"). Relations are used as counter-evidence against false contradictions and are shown
  to the focused passes as facts. They are never findings by themselves.

Rules do not accuse wording by keyword. Each rule has positive and negative controls in tests/test_rules.py.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal

from ..models import Block, BlockKind, Category, Document, FindingType, Impact, Scope
from .facts import LABEL_RE, DocumentFacts, Quantity, quantities

RFC_9110 = "RFC 9110 (HTTP Semantics)"


@dataclass
class RuleCandidate:
    rule_id: str
    scope: Scope
    criterion: str
    type: FindingType
    title: str
    explanation: str
    evidence: list[tuple[str, str]]  # (block_id, exact substring of the block text)
    mechanical: bool
    category: Category = Category.DEFECT
    impact: Impact = field(default_factory=Impact)
    suggestion: str | None = None
    impact_text: str | None = None
    reference: str | None = None
    requirement_ids: list[str] = field(default_factory=list)


@dataclass
class Relation:
    kind: str
    block_ids: tuple[str, ...]
    consistent: bool
    text: str
    values: tuple[Decimal, ...]


# --------------------------------------------------------------------------- helpers


def _sentence(text: str, start: int, end: int) -> str:
    begin = max(text.rfind(". ", 0, start) + 2 if text.rfind(". ", 0, start) >= 0 else 0, 0)
    stop = text.find(". ", end)
    return text[begin:stop + 1 if stop >= 0 else len(text)].strip() or text[start:end]


def _fmt(value: Decimal) -> str:
    normal = value.normalize()
    text = f"{normal:f}"
    if "." in text:
        whole, fraction = text.split(".")
    else:
        whole, fraction = text, ""
    grouped = f"{int(whole):,}".replace(",", " ")
    return grouped + (f",{fraction}" if fraction else "")


_STOP = set("""и в во на по для при из от до не или а но что это как так же также его ее её их они она оно мы вы
the a an of to in on for by with and or not is are be as at from that this which""".split())


def stems(text: str) -> set[str]:
    words = re.findall(r"[A-Za-zА-Яа-яЁё]{4,}", text.lower().replace("ё", "е"))
    return {word[:6] for word in words if word not in _STOP}


_MODIFIERS = re.compile(r"не более|не менее|максимум|минимум|лимит|предел|потолок|округл|не выше|не ниже|cap|maximum|minimum|"
                        r"at most|at least|round", re.IGNORECASE)


# --------------------------------------------------------------------------- arithmetic: rate × base = result


def _money(values: list[Quantity]) -> list[Quantity]:
    return [quantity for quantity in values if quantity.kind in ("money_major", "money_minor")]


def _agrees(base: Decimal, rate: Decimal, result: Decimal) -> bool:
    expected = base * rate / Decimal(100)
    if abs(result - expected) <= max(Decimal("0.01"), abs(expected) * Decimal("0.005")):
        return True
    return result in {expected.quantize(Decimal(1), rounding=mode) for mode in (ROUND_FLOOR, ROUND_CEILING, ROUND_HALF_UP)}


def percent_relations(document: Document) -> tuple[list[Relation], list[RuleCandidate]]:
    """Check worked examples (a base amount and a result amount) against percentage rates stated nearby."""
    relations: list[Relation] = []
    candidates: list[RuleCandidate] = []
    rate_blocks = [(block, [q for q in quantities(block) if q.kind == "percent"]) for block in document.blocks]
    rate_blocks = [(block, rates) for block, rates in rate_blocks if rates]
    if not rate_blocks:
        return relations, candidates
    for block in document.blocks:
        if block.kind is BlockKind.HEADING:
            continue
        amounts = _money(quantities(block))
        currencies = {(q.kind, q.unit) for q in amounts}
        if len(amounts) != 2 or len(currencies) != 1:
            continue
        base, result = sorted(amounts, key=lambda q: q.value, reverse=True)
        if base.value == result.value or base.value == 0:
            continue
        example_stems = stems(block.text + " " + " ".join(block.section_path))
        scope_rates: list[tuple[Block, Quantity]] = []
        for rate_block, rates in rate_blocks:
            related = rate_block.id == block.id or len(stems(rate_block.text) & example_stems) >= 1
            if related:
                scope_rates += [(rate_block, rate) for rate in rates]
        if not scope_rates:
            continue
        matching = [(rate_block, rate) for rate_block, rate in scope_rates if _agrees(base.value, rate.value, result.value)]
        example_text = f"{_fmt(base.value)} × {{rate}} % = {_fmt(result.value)}"
        if matching:
            rate_block, rate = matching[0]
            relations.append(Relation(
                "percent_example", tuple(dict.fromkeys((rate_block.id, block.id))), True,
                f"Пример согласуется с правилом: {example_text.format(rate=_fmt(rate.value))} "
                f"({rate_block.location()} и {block.location()}).", (rate.value, base.value, result.value)))
            continue
        if len(scope_rates) != 1:
            continue  # several candidate rates and none matches: which rule the example illustrates is unclear
        rate_block, rate = scope_rates[0]
        if _MODIFIERS.search(block.text) or _MODIFIERS.search(rate_block.text):
            continue  # a cap, minimum or rounding rule may explain the difference; leave it to the reviewers
        expected = base.value * rate.value / Decimal(100)
        relations.append(Relation(
            "percent_example", tuple(dict.fromkeys((rate_block.id, block.id))), False,
            f"Пример не согласуется с правилом: {_fmt(base.value)} × {_fmt(rate.value)} % = {_fmt(expected)}, "
            f"а в примере {_fmt(result.value)}.", (rate.value, base.value, result.value)))
        candidates.append(RuleCandidate(
            rule_id="arith.percent_example", scope=Scope.SET, criterion="set_consistent", type=FindingType.INCONSISTENCY,
            title="Пример расчёта не согласуется со ставкой",
            explanation=(f"По ставке {_fmt(rate.value)} % от {_fmt(base.value)} должно получиться {_fmt(expected)}, "
                         f"а в примере указано {_fmt(result.value)}. Либо ставка, либо пример неверны."),
            evidence=[(rate_block.id, _sentence(rate_block.text, rate.start, rate.end)),
                      (block.id, _sentence(block.text, result.start, result.end))],
            mechanical=False,
            impact=Impact(conflicting_obligations=True, blocks_testing=True, customer_or_money_impact=True),
            suggestion="Пересчитать пример по действующей ставке или исправить ставку; указать правило округления.",
            impact_text="Тест по примеру и реализация по правилу дадут разные суммы.",
        ))
    return relations, candidates


# --------------------------------------------------------------------------- identifiers and references


def label_rules(document: Document, facts: DocumentFacts) -> list[RuleCandidate]:
    candidates: list[RuleCandidate] = []
    definitions: dict[str, list] = {}
    for label in facts.labels:
        if label.role == "definition":
            definitions.setdefault(label.label, []).append(label)
    for name, all_places in definitions.items():
        # A table row that starts with an id (a traceability matrix, a test table) only REFERS to an item defined in the
        # body; rows are definitions only when the id has no definition outside tables.
        body = [place for place in all_places if document.block(place.block_id).kind is not BlockKind.TABLE_ROW]
        places = body or all_places
        blocks = list(dict.fromkeys(place.block_id for place in places))
        if len(blocks) < 2:
            continue
        if body:
            texts = {re.sub(r"\W+", " ", document.block(block_id).text).strip().lower() for block_id in blocks}
            if len(texts) < 2:
                continue  # the same text repeated verbatim is a duplicate, not two definitions
        else:
            tables = [document.block(block_id).table_id for block_id in blocks]
            repeated = {table for table in tables if tables.count(table) > 1}
            if not repeated:
                continue  # rows of different tables: a matrix per section, not one table defining an id twice
            places = [place for place in places if document.block(place.block_id).table_id in repeated]
        candidates.append(RuleCandidate(
            rule_id="id.duplicate_definition", scope=Scope.SET, criterion="set_traceable", type=FindingType.TRACEABILITY_GAP,
            title=f"Идентификатор {name} присвоен нескольким разным пунктам",
            explanation=(f"Идентификатор {name} начинает {len(blocks)} разных пункта документа. Ссылка на {name} из тестов, "
                         "задач или изменений будет неоднозначной."),
            evidence=[(place.block_id, _sentence(document.block(place.block_id).text, place.start, place.end))
                      for place in places[:3]], mechanical=True,
            impact=Impact(),
            suggestion=f"Присвоить пунктам уникальные идентификаторы и обновить ссылки на {name}.",
            impact_text="Прослеживаемость требований к тестам и изменениям нарушается.",
        ))
    prefixes = {re.match(r"^(.*?)-?\d", name).group(1) for name in definitions}
    defined = set(definitions)
    for block in document.blocks:  # an id that is the whole content of ANY table cell is defined there (not only the first column)
        for cell in block.cells or []:
            plain = _plain_cell(cell)
            if LABEL_RE.fullmatch(plain):
                defined.add(plain)
    reported: set[str] = set()
    for label in facts.labels:
        if label.role != "reference" or label.label in defined or label.label in reported:
            continue
        prefix = re.match(r"^(.*?)-?\d", label.label).group(1)
        if prefix not in prefixes or len(definitions) < 2:
            continue  # only references in the document's own identifier scheme are checked
        reported.add(label.label)
        candidates.append(RuleCandidate(
            rule_id="id.unresolved_reference", scope=Scope.SET, criterion="set_traceable", type=FindingType.TRACEABILITY_GAP,
            title=f"Ссылка на несуществующий пункт {label.label}",
            explanation=(f"Документ ссылается на {label.label}, но пункта с таким идентификатором в нём нет "
                         f"(определены: {', '.join(sorted(defined)[:12])})."),
            evidence=[(label.block_id, _sentence(document.block(label.block_id).text, label.start, label.end))],
            mechanical=False,  # the id may be defined in a form the fact extractor does not see: the critic decides
            impact=Impact(blocks_implementation=True),
            suggestion=f"Добавить пункт {label.label} или исправить ссылку.",
            impact_text="Обязательство, на которое ссылается текст, не определено.",
        ))
    return candidates


# --------------------------------------------------------------------------- HTTP semantics (RFC 9110)

REASON_PHRASES = {
    200: "ok", 201: "created", 202: "accepted", 204: "no content", 301: "moved permanently", 302: "found",
    304: "not modified", 400: "bad request", 401: "unauthorized", 403: "forbidden", 404: "not found",
    405: "method not allowed", 409: "conflict", 410: "gone", 415: "unsupported media type",
    422: "unprocessable", 429: "too many requests", 500: "internal server error", 502: "bad gateway",
    503: "service unavailable", 504: "gateway timeout",
}
_PHRASE_RE = re.compile(r"\b(" + "|".join(sorted({phrase for phrase in REASON_PHRASES.values() if phrase != "ok"},
                                                 key=len, reverse=True)) + r")\b", re.IGNORECASE)


_ATTACHED_PHRASE = re.compile(r"(?:[ \t]*[-–—:][ \t]*|[ \t]+)" + _PHRASE_RE.pattern, re.IGNORECASE)
_BARE_PHRASE = re.compile(_PHRASE_RE.pattern, re.IGNORECASE)


def _plain_cell(cell: str) -> str:
    return re.sub(r"[*_`]", "", cell).strip()


def _label_of_code(document: Document, block_id: str, code: int, start: int, end: int) -> tuple[str, str] | None:
    """(phrase as written, quoted source text) if a reason phrase is DIRECTLY attached to the code.

    Attached means: the code, optional spaces and one of «- – — :» (or just a space), then the phrase; or the code and
    the phrase are each the whole content of adjacent cells of one table row. A phrase that merely occurs somewhere
    nearby («returns 200 when the account is found», «500 тенге, заявка accepted») is not a label of the code.
    """
    block = document.block(block_id)
    attached = _ATTACHED_PHRASE.match(block.text, end)
    if attached:
        return attached.group(1), block.text[start:attached.end()].strip()
    if block.kind is BlockKind.TABLE_ROW and block.cells:
        for index, cell in enumerate(block.cells):
            if _plain_cell(cell) != str(code):
                continue
            for other in (index - 1, index + 1):
                if 0 <= other < len(block.cells):
                    phrase = _BARE_PHRASE.fullmatch(_plain_cell(block.cells[other]))
                    if phrase:
                        low, high = sorted((index, other))
                        return phrase.group(1), " | ".join(block.cells[low:high + 1])
    return None


def status_phrase_rule(document: Document, facts: DocumentFacts) -> list[RuleCandidate]:
    """A status code written with the reason phrase of a DIFFERENT standard code (e.g. «200 — Created»)."""
    candidates: list[RuleCandidate] = []
    seen: set[tuple[str, str]] = set()
    for block_id, code, start, end in facts.status_codes:
        found = _label_of_code(document, block_id, code, start, end)
        if found is None or code not in REASON_PHRASES:
            continue
        written, quote = found
        if (block_id, quote) in seen:
            continue
        seen.add((block_id, quote))
        phrase = written.lower()
        if REASON_PHRASES[code] == phrase or (code == 422 and phrase.startswith("unprocessable")):
            continue
        owner = next((other for other, value in REASON_PHRASES.items() if value == phrase), None)
        if owner is None or owner == code:
            continue
        candidates.append(RuleCandidate(
            rule_id="http.status_reason_mismatch", scope=Scope.SET, criterion="set_consistent", type=FindingType.NONCONFORMING,
            title=f"Код {code} подписан фразой «{written}», которая означает код {owner}",
            explanation=(f"В реестре кодов HTTP ({RFC_9110}, раздел 15) фраза «{written}» соответствует коду {owner}, "
                         f"а код {code} — фразе «{REASON_PHRASES[code].title()}». Из текста неясно, какой код возвращается."),
            evidence=[(block_id, quote)], mechanical=True,
            impact=Impact(), reference=RFC_9110,
            suggestion=f"Привести код и подпись к одному значению ({code} {REASON_PHRASES[code].title()} или {owner} "
                       f"{REASON_PHRASES[owner].title()}).",
            impact_text="Разработчик и тестировщик могут ожидать разные коды ответа.",
        ))
    return candidates


_STATE_CHANGE = re.compile(r"сохран|изменени|изменя|замен|обнов|удал|созда|запис|отключ|включени|установ|\bsave|update|"
                           r"delete|create|modify|\bset[A-Z_]|\bset\b|write|replace", re.IGNORECASE)
_SAFE = {"GET", "HEAD", "OPTIONS"}


def method_semantics_rule(document: Document, facts: DocumentFacts) -> list[RuleCandidate]:
    """A safe method (GET/HEAD) declared for an operation that the document NAMES as changing state.

    Only the operation's own name is inspected — the block that declares the method (with its path) and the headings
    of its section. Words in the body of the section (for example «дата создания» in a response table) are not used.
    """
    candidates: list[RuleCandidate] = []
    seen: set[str] = set()
    headings = {block.id: block for block in document.blocks if block.kind is BlockKind.HEADING}
    for fact in facts.methods:
        if fact.method not in _SAFE:
            continue
        block = document.block(fact.block_id)
        section = block.section_id or block.id
        if section in seen:
            continue
        evidence_block = None
        match = _STATE_CHANGE.search(block.text)
        if match:
            evidence_block = (block, match)
        elif fact.path and _STATE_CHANGE.search(fact.path):
            evidence_block = (block, None)
        else:
            for heading_id in [block.section_id] if block.section_id in headings else []:
                heading = headings[heading_id]
                found = _STATE_CHANGE.search(heading.text)
                if found:
                    evidence_block = (heading, found)
        if evidence_block is None:
            continue
        seen.add(section)
        other, match = evidence_block
        declared = _sentence(block.text, fact.start, fact.end)
        evidence = [(block.id, declared)]
        if other is not block and match is not None:
            evidence.append((other.id, _sentence(other.text, match.start(), match.end())))
        candidates.append(RuleCandidate(
            # stage 5К: the document against an external standard, not two places of the document against each other —
            # `nonconforming` (like `http.status_reason_mismatch`), so one place in the document is the whole evidence
            rule_id="http.safe_method_changes_state", scope=Scope.SET, criterion="set_consistent", type=FindingType.NONCONFORMING,
            title=f"Метод {fact.method} назначен операции, которая меняет данные",
            explanation=(f"По {RFC_9110}, разделы 9.2.1 и 9.3.1, метод {fact.method} безопасный: он не должен менять состояние "
                         "на сервере, а промежуточные узлы и клиенты вправе повторять и кэшировать такие запросы. В документе "
                         "этот метод описывает операцию, которая сохраняет или изменяет данные."),
            evidence=evidence, mechanical=False, impact=Impact(customer_or_money_impact=True), reference=RFC_9110,
            suggestion="Назначить операции изменения метод POST, PUT или PATCH, а для чтения описать отдельный метод GET.",
            impact_text="Повтор или кэширование запроса может изменить настройки клиента без его действия.",
        ))
    return candidates


def field_type_rule(document: Document, facts: DocumentFacts) -> list[RuleCandidate]:
    """The same field declared with different data types in two parameter tables (request vs response)."""
    candidates: list[RuleCandidate] = []
    by_name: dict[str, list] = {}
    for fact in facts.fields:
        if fact.type_name:
            by_name.setdefault(fact.name, []).append(fact)
    for name, items in by_name.items():
        types = {re.split(r"[\s(]", item.type_name)[0] for item in items}
        tables = {item.table_id for item in items}
        if len(types) < 2 or len(tables) < 2:
            continue
        first, second = items[0], next(item for item in items[1:] if re.split(r"[\s(]", item.type_name)[0] != re.split(r"[\s(]", items[0].type_name)[0])
        candidates.append(RuleCandidate(
            rule_id="api.field_type_mismatch", scope=Scope.SET, criterion="set_consistent", type=FindingType.INCONSISTENCY,
            title=f"Поле {name} имеет разные типы в разных таблицах",
            explanation=(f"Поле {name} описано как {first.type_name} ({first.section or 'таблица ' + str(first.table_id)}) и как "
                         f"{second.type_name} ({second.section or 'таблица ' + str(second.table_id)}). Если различие намеренное, "
                         "документ должен это объяснять."),
            evidence=[(first.block_id, document.block(first.block_id).cells[0]), (second.block_id, document.block(second.block_id).cells[0])],
            mechanical=False, category=Category.DEFECT, impact=Impact(blocks_implementation=True),
            suggestion=f"Указать один тип для {name} или описать, почему в ответе он другой.",
            impact_text="Клиент и сервер могут по-разному сериализовать и проверять значение.",
        ))
    return candidates


# --------------------------------------------------------------------------- money units and ranges

_CONVERSION = re.compile(r"1\s?(?:₸|тенге|руб\w*|₽|\$|долл\w*|€|евро)\s?=\s?100|100\s?(?:тиын\w*|коп\w*|цент\w*)\s?=\s?1", re.IGNORECASE)


_UNIT_WORDS = {  # currency: (major units, minor units)
    "KZT": (r"тенге|₸|\bKZT\b", r"тиын\w*|\btiyn\b"),
    "RUB": (r"руб\w*|₽|\bRUB\b", r"копе\w+|\bкоп\b\.?"),
    "USD": (r"\bUSD\b|\$|долл\w*|dollars?", r"цент\w*|\bcents?\b"),
}


def money_unit_rule(document: Document, facts: DocumentFacts) -> list[RuleCandidate]:
    """Amounts of one currency in both major and minor units without a stated conversion rule."""
    if any(_CONVERSION.search(block.text) for block in document.blocks):
        return []
    candidates: list[RuleCandidate] = []
    for major_pattern, minor_pattern in _UNIT_WORDS.values():
        minor = [(block, match) for block in document.blocks
                 for match in re.finditer(minor_pattern, block.text, re.IGNORECASE)]
        major = [(block, match) for block in document.blocks
                 for match in re.finditer(major_pattern, block.text, re.IGNORECASE)]
        if not minor or not major:
            continue
        minor_block, minor_match = minor[0]
        major_block, major_match = next(((b, m) for b, m in major if b.id == minor_block.id), major[0])
        evidence = [(minor_block.id, _sentence(minor_block.text, minor_match.start(), minor_match.end()))]
        if major_block.id != minor_block.id or _sentence(major_block.text, major_match.start(), major_match.end()) != evidence[0][1]:
            evidence.append((major_block.id, _sentence(major_block.text, major_match.start(), major_match.end())))
        candidates.append(RuleCandidate(
            rule_id="money.mixed_units", scope=Scope.SET, criterion="set_consistent", type=FindingType.INCONSISTENCY,
            title="Суммы одной валюты заданы в разных единицах без правила пересчёта",
            explanation=("Часть сумм указана в основных единицах валюты, часть — в дробных (например, тиынах или копейках), "
                         "а правило пересчёта и точность сравнения в документе не заданы."),
            evidence=evidence, mechanical=False, category=Category.QUESTION, impact=Impact(customer_or_money_impact=True),
            suggestion="Указать единицу хранения и сравнения сумм и правило пересчёта (1 = 100 дробных единиц, округление).",
            impact_text="Сравнение сумм в разных единицах без пересчёта даёт ошибку в 100 раз.",
        ))
    return candidates


def range_rule(document: Document, facts: DocumentFacts) -> list[RuleCandidate]:
    """Two ranges that share one bound but differ in the other usually describe the same value inconsistently."""
    candidates: list[RuleCandidate] = []
    items = facts.ranges
    reported: set[tuple[str, str]] = set()
    for index, first in enumerate(items):
        for second in items[index + 1:]:
            if first.block_id == second.block_id:
                continue
            if first.kind != second.kind and "plain" not in (first.kind, second.kind):
                continue
            shared_low, shared_high = first.low == second.low, first.high == second.high
            if shared_low == shared_high:  # identical ranges agree; ranges without a shared bound are different values
                continue
            key = tuple(sorted((first.block_id, second.block_id)))
            if key in reported:
                continue
            reported.add(key)
            a, b = document.block(first.block_id), document.block(second.block_id)
            candidates.append(RuleCandidate(
                rule_id="num.range_mismatch", scope=Scope.SET, criterion="set_consistent", type=FindingType.INCONSISTENCY,
                title="Диапазоны значений в разных местах документа расходятся",
                explanation=(f"В одном месте задан диапазон {_fmt(first.low)}–{_fmt(first.high)}, в другом — "
                             f"{_fmt(second.low)}–{_fmt(second.high)}: одна граница совпадает, другая нет. Если это одно и то же "
                             "значение, границы противоречат друг другу."),
                evidence=[(a.id, _sentence(a.text, first.start, first.end)), (b.id, _sentence(b.text, second.start, second.end))],
                mechanical=False,
                impact=Impact(conflicting_obligations=True, blocks_testing=True),
                suggestion="Привести границы к одному значению или пояснить, что это разные величины.",
                impact_text="Проверка на границе даст разный результат в зависимости от того, какой текст взят за основу.",
            ))
    return candidates


# --------------------------------------------------------------------------- document structure


_PLACEHOLDER = re.compile(r"^\s*(TBD|TODO|to be (?:defined|determined|confirmed)|N/?A|будет (?:определ|уточн|добавл)\w*.*|"
                          r"заполня(?:ется|ются)\b.*|уточняется.*|\[[^\]]{0,40}\]|<[^>]{0,40}>|\.\.\.|…)\s*\.?\s*$", re.IGNORECASE)
_SIGNOFF = re.compile(r"ФИО|подпис|согласу|signature|approv|утвержд", re.IGNORECASE)


def empty_section_rule(document: Document) -> list[RuleCandidate]:
    """A section heading with no content, or only a placeholder phrase, and no subsections."""
    candidates: list[RuleCandidate] = []
    blocks = document.blocks
    for index, block in enumerate(blocks):
        if block.kind is not BlockKind.HEADING:
            continue
        body: list[Block] = []
        for following in blocks[index + 1:]:
            if following.kind is BlockKind.HEADING and (following.level or 1) <= (block.level or 1):
                break
            body.append(following)
        if any(item.kind is BlockKind.HEADING for item in body):
            continue  # content lives in subsections
        content = [item for item in body if not item.is_blank]
        if any(_SIGNOFF.search(item.text) for item in body) or _SIGNOFF.search(block.text):
            continue  # an unsigned approval table is a workflow state, not a requirements defect
        placeholders = [item for item in content if _PLACEHOLDER.match(item.text)]
        if content and len(placeholders) < len(content):
            continue
        if index == len(blocks) - 1 and not body and (block.level or 1) == 1:
            continue
        following_block = blocks[index + 1] if index + 1 < len(blocks) else None
        if (block.level or 1) == 1 and following_block is not None and following_block.kind is BlockKind.HEADING:
            continue  # a document title followed directly by a heading is a title, not an empty section
        evidence = [(block.id, block.text)] + [(item.id, item.text) for item in placeholders[:1]]
        candidates.append(RuleCandidate(
            rule_id="doc.empty_section", scope=Scope.SET, criterion="set_complete", type=FindingType.INCOMPLETE,
            title=f"Раздел «{block.text[:80]}» не заполнен",
            explanation=("Раздел есть в документе, но его содержание отсутствует или заменено заготовкой"
                         + (f" («{placeholders[0].text.strip()[:60]}»)." if placeholders else ".")),
            evidence=evidence,
            mechanical=False,  # a figure or a scanned table has no text in the parsed source: the critic decides
            suggestion="Заполнить раздел или явно указать, что он не применяется, с причиной.",
            impact_text="Сведения, ради которых раздел заведён, придётся выяснять отдельно.",
        ))
    return candidates


def transition_rule(document: Document, facts: DocumentFacts) -> list[RuleCandidate]:
    """A transition that one place allows and another forbids, or a transition out of a state declared final."""
    candidates: list[RuleCandidate] = []
    allowed = [fact for fact in facts.transitions if fact.polarity == "allowed"]
    forbidden = [fact for fact in facts.transitions if fact.polarity == "forbidden"]
    terminal = [fact for fact in facts.transitions if fact.polarity == "terminal"]
    for permit in allowed:
        conflict = next((fact for fact in forbidden if (fact.source, fact.target) == (permit.source, permit.target)
                         and fact.block_id != permit.block_id), None)
        final = next((fact for fact in terminal if fact.source == permit.source and fact.block_id != permit.block_id), None)
        other = conflict or final
        if other is None:
            continue
        a, b = document.block(permit.block_id), document.block(other.block_id)
        what = ("запрещён в другом месте" if conflict else f"хотя статус {permit.source} объявлен конечным")
        candidates.append(RuleCandidate(
            rule_id="state.transition_conflict", scope=Scope.SET, criterion="set_consistent", type=FindingType.CONTRADICTION,
            title=f"Переход {permit.source} → {permit.target} разрешён и {('запрещён' if conflict else 'невозможен')}",
            explanation=f"Одно место документа допускает переход {permit.source} → {permit.target}, {what}.",
            evidence=[(a.id, _sentence(a.text, permit.start, permit.end)), (b.id, _sentence(b.text, other.start, other.end))],
            mechanical=False, impact=Impact(conflicting_obligations=True, blocks_implementation=True, blocks_testing=True),
            suggestion="Определить, допустим ли переход, и описать жизненный цикл статусов в одном месте.",
            impact_text="Модель статусов нельзя реализовать так, чтобы выполнялись оба утверждения.",
        ))
    return candidates


RULE_IDS = (
    "arith.percent_example", "id.duplicate_definition", "id.unresolved_reference", "http.status_reason_mismatch",
    "http.safe_method_changes_state", "api.field_type_mismatch", "money.mixed_units", "num.range_mismatch",
    "doc.empty_section", "state.transition_conflict",
)


def run_rules(document: Document, facts: DocumentFacts) -> tuple[list[RuleCandidate], list[Relation]]:
    relations, arithmetic = percent_relations(document)
    candidates = [
        *arithmetic,
        *label_rules(document, facts),
        *status_phrase_rule(document, facts),
        *method_semantics_rule(document, facts),
        *field_type_rule(document, facts),
        *money_unit_rule(document, facts),
        *range_rule(document, facts),
        *empty_section_rule(document),
        *transition_rule(document, facts),
    ]
    return candidates, relations


def quote_values(text: str) -> set[Decimal]:
    """Non-plain numbers (money, percent, durations) mentioned in a quote."""
    pseudo = Block(id="Q", kind=BlockKind.PARAGRAPH, text=text)
    return {quantity.value for quantity in quantities(pseudo) if quantity.kind != "plain"}
