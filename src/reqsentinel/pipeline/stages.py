"""Review stages: each requirement individually, then focused passes over the requirement set.

Set-level analysis is an explicit, bounded workflow instead of one request:
- set_acceptance — every acceptance criterion against the rules that determine its result;
- set_logic — conflicts between rules; numbers, units, time semantics, states and terminology;
- set_interface — the interface contract and its fit with the rest of the document (only if one exists);
- set_review — omissions, traceability and the set criteria assessments.
Deterministic candidate generation (relationship model, facts, rule observations) tells each pass what to
examine first; every pass records its coverage, so a dimension is never skipped silently.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..analysis.facts import DocumentFacts
from ..analysis.graph import RelationshipModel
from ..analysis.rules import Relation, _fmt
from ..errors import BudgetExceeded, LLMError, LLMOutputError, LLMQuotaError, LLMUnavailable, ReqSentinelError
from ..llm.base import StructuredClient
from ..models import (
    AnalysisPass,
    Block,
    BlockKind,
    BlockRole,
    Category,
    CriterionAssessment,
    Document,
    Finding,
    PassStatus,
    Requirement,
    RequirementKind,
    RequirementReview,
    Scope,
    ScopeCheck,
    SourceSpan,
    Status,
)
from ..rubric import INDIVIDUAL_IDS, SET_IDS
from ..rubric import title as criterion_title
from ..textnorm import shorten
from .decide import unit_breakdown
from .prompts import (
    SYSTEM,
    acceptance_prompt,
    baseline_prompt,
    inert_line,
    interface_prompt,
    logic_followup_prompt,
    logic_prompt,
    review_prompt,
    set_review_prompt,
)
from .severity import LOW_CONFIDENCE
from .verify import (
    BlockOwners,
    _finalise,
    out_of_scope_candidate,
    verify_evidence,
    verify_requirement_finding,
    verify_set_finding,
)
from .wire import (
    Aspect,
    BaselineScope,
    Dimension,
    WireAcceptanceReview,
    WireBaseline,
    WireEvidence,
    WireInterfaceReview,
    WireLogicReview,
    WireReview,
    WireSetFinding,
    WireSetReview,
)

FULL_CONTEXT_CHAR_LIMIT = 120_000  # documents up to this size are always shown to the model in full
NO_PROOF_NOTE = "(Замечание модели без подтверждённой цитаты: нарушением не считается, требует взгляда человека.)"
NOT_REVIEWED_NOTE = "Модель не вернула оценку по этому требованию — проверка не выполнена."
STOP_ERRORS = (LLMQuotaError, LLMUnavailable, BudgetExceeded)
MAX_PAIRS = 60  # rule pairs answered one by one in the single set_logic request (compact lines, about 1.5k prompt tokens)
MAX_CONTRACT_PAIRS = 60  # contract-internal pairs listed for the interface pass
MAX_FACT_LINES = 60
DIMENSION_RU = {
    Dimension.RULES: "правила", Dimension.NUMBERS_UNITS: "числа и единицы", Dimension.TIME: "время и сроки",
    Dimension.TERMINOLOGY: "термины", Dimension.STATES: "статусы и состояния",
}
ASPECT_RU = {
    Aspect.METHOD_SEMANTICS: "семантика метода", Aspect.PARAMETERS: "параметры", Aspect.RESPONSE_FIELDS: "поля ответа",
    Aspect.STATUS_CODES: "коды ответа", Aspect.ERRORS: "ошибки", Aspect.EXAMPLES: "примеры",
    Aspect.INTEGRATION_FIT: "согласование с документом", Aspect.PRECONDITIONS: "предусловия бизнес-правил",
}


@dataclass
class PassResult:
    record: AnalysisPass
    candidates: list[Finding] = field(default_factory=list)
    assessments: list[CriterionAssessment] = field(default_factory=list)
    error: ReqSentinelError | None = None
    scope_checks: list[ScopeCheck] = field(default_factory=list)


def _context_blocks(document: Document, batch: list[Requirement]) -> list[Block] | None:
    """Whole document when it fits; otherwise the sections that contain the batch plus document preamble."""
    if sum(len(block.text) for block in document.blocks) <= FULL_CONTEXT_CHAR_LIMIT:
        return None
    wanted = {block_id for requirement in batch for block_id in requirement.block_ids}
    sections = {document.block(block_id).section_id for block_id in wanted}
    return [block for block in document.blocks if block.section_id in sections or block.section_id is None]


def review_requirements(client: StructuredClient, document: Document, requirements: list[Requirement], batch_size: int,
                        owners: BlockOwners | None = None) -> tuple[list[RequirementReview], list[Finding], list[str], ReqSentinelError | None]:
    by_id = {requirement.id: requirement for requirement in requirements}
    model_status: dict[tuple[str, str], Status] = {}
    candidates: list[Finding] = []
    problems: list[str] = []
    stopped: ReqSentinelError | None = None
    for start in range(0, len(requirements), batch_size):
        batch = requirements[start:start + batch_size]
        stage = f"review_{start // batch_size + 1:02d}"
        try:
            wire = client.call(stage, SYSTEM, review_prompt(document, _context_blocks(document, batch), batch, requirements),
                               WireReview)
        except STOP_ERRORS as exc:
            stopped = exc
            break
        except LLMError as exc:  # blocked prompt, SAFETY/RECITATION, HTTP 400/413, schema failure: this batch only
            problems.append(f"Этап {stage} не выполнен: {exc.message}")
            continue
        batch_ids = {requirement.id for requirement in batch}
        for entry in wire.reviews:
            requirement_id = entry.requirement_id.strip()
            if requirement_id in batch_ids:
                for criterion in INDIVIDUAL_IDS:
                    model_status[(requirement_id, criterion)] = getattr(entry.statuses, criterion)
        for item in wire.findings:
            if item.requirement_id.strip() not in batch_ids:
                candidates.append(out_of_scope_candidate(
                    item, f"Модель дала замечание по требованию «{item.requirement_id.strip()[:40]}», которого не было в "
                          f"запрошенной группе ({stage}) — кандидат не рассматривался."))
                continue
            finding = verify_requirement_finding(document, item, by_id, owners or {})
            finding.found_by = "review_each"
            candidates.append(finding)

    reviews: list[RequirementReview] = []
    for requirement in requirements:
        reviewed = (requirement.id, INDIVIDUAL_IDS[0]) in model_status
        if not reviewed and stopped is None:
            problems.append(f"Требование {requirement.id} не получило оценки модели.")
        assessments = [
            CriterionAssessment(criterion=criterion, status=Status.UNCERTAIN,
                                model_status=model_status.get((requirement.id, criterion)),
                                note=None if reviewed else NOT_REVIEWED_NOTE)
            for criterion in INDIVIDUAL_IDS
        ]
        reviews.append(RequirementReview(requirement_id=requirement.id, assessments=assessments, reviewed=reviewed))
    if stopped is not None:
        missing = sum(not review.reviewed for review in reviews)
        problems.append(f"Проверка отдельных требований остановлена ({stopped.code}): без оценки осталось {missing} требований.")
    return reviews, candidates, problems, stopped


# --------------------------------------------------------------------------- context for the passes


def _label(requirement: Requirement) -> str:
    return f"{requirement.id} ({inert_line(requirement.original_id)})" if requirement.original_id else requirement.id


def fact_lines(document: Document, facts: DocumentFacts, relations: list[Relation], block_ids: set[str] | None = None) -> list[str]:
    lines: list[str] = []
    for block in document.blocks:
        if block_ids is not None and block.id not in block_ids:
            continue
        local = facts.by_block(block.id)
        parts: list[str] = []
        money = [q for q in local["quantities"] if q.kind != "plain"]
        if money:
            parts.append("величины: " + ", ".join(block.text[q.start:q.end] for q in money[:8]))
        if local["ranges"]:
            parts.append("диапазоны: " + ", ".join(f"{_fmt(r.low)}–{_fmt(r.high)}" for r in local["ranges"][:4]))
        for fact in local["text"][:4]:
            parts.append(("время" if fact.kind == "temporal" else "частота") + f": «{fact.text}»")
        for fact in local["transitions"][:4]:
            parts.append(f"статусы: {fact.source}" + (f" → {fact.target}" if fact.target else "") + f" ({fact.polarity})")
        if parts:
            lines.append(f"[{block.id}] " + "; ".join(parts))
    for relation in relations:
        if block_ids is None or set(relation.block_ids) & block_ids:
            lines.append(f"[{', '.join(relation.block_ids)}] проверено кодом: {relation.text}")
    return lines[:MAX_FACT_LINES]


def _record(pass_id: str, title: str, method: str, status: PassStatus, **extra) -> AnalysisPass:
    return AnalysisPass(id=pass_id, title=title, method=method, status=status, **extra)


def _run(client: StructuredClient, stage: str, prompt: str, wire_type, record: AnalysisPass):
    try:
        return client.call(stage, SYSTEM, prompt, wire_type), None
    except STOP_ERRORS as exc:
        record.status = PassStatus.FAILED
        record.reason = f"Обращение к модели не выполнено ({exc.code}): {exc.message}"
        return None, exc
    except LLMError as exc:  # only this pass fails; the run continues
        record.status = PassStatus.FAILED
        record.reason = (f"Ответ модели не прошёл проверку схемы: {exc.message}" if isinstance(exc, LLMOutputError)
                         else f"Модель не вернула ответ на этом этапе ({exc.code}): {exc.message}")
        return None, None


def _coverage_note(record: AnalysisPass) -> None:
    """A pass that ran but did not confirm every unit it was given says so — partial coverage is never silent."""
    if record.units_total and record.units_checked is not None and record.units_checked < record.units_total:
        causes = unit_breakdown(record)
        record.notes.insert(0, f"Модель подтвердила проверку {record.units_checked} из {record.units_total} "
                               f"{record.unit_name}; " + (f"не подтверждены: {causes}." if causes else "остальные не подтверждены."))


def _set_candidates(document, wire_findings, requirements, owners, pass_id) -> list[Finding]:
    by_id = {requirement.id: requirement for requirement in requirements}
    found = []
    for item in wire_findings:
        finding = verify_set_finding(document, item, by_id, owners)
        finding.found_by = pass_id
        found.append(finding)
    return found


def acceptance_pass(client, document, requirements, model: RelationshipModel, facts, relations, owners) -> PassResult:
    title = "Критерии приёмки против правил"
    criteria = [requirement for requirement in requirements if requirement.kind is RequirementKind.ACCEPTANCE]
    if not criteria:
        return PassResult(_record("set_acceptance", title, "llm", PassStatus.NOT_APPLICABLE,
                                  reason="В документе нет выделенных критериев приёмки.", unit_name="критериев приёмки",
                                  units_total=0, units_checked=0))
    rules = {RequirementKind.FUNCTIONAL, RequirementKind.NON_FUNCTIONAL, RequirementKind.DATA, RequirementKind.CONSTRAINT,
             RequirementKind.INTEGRATION, RequirementKind.INTERFACE, RequirementKind.UI, RequirementKind.BUSINESS_GOAL}
    hints = []
    for criterion in criteria:
        related = model.related(criterion.id, limit=4, kinds=rules)
        others = [f"{_label(model.nodes[edge.b if edge.a == criterion.id else edge.a].requirement)} "
                  f"({'; '.join(edge.reasons) or 'слабая связь'})" for edge in related]
        hints.append(f"{_label(criterion)} [{', '.join(criterion.block_ids)}]: {shorten(criterion.statement, 140)} | "
                     f"связанные требования: {', '.join(others) or 'не найдены по тексту — ищите по всему документу'}")
    blocks = {block_id for requirement in requirements for block_id in requirement.block_ids}
    record = _record("set_acceptance", title, "llm", PassStatus.DONE, stage="set_acceptance", unit_name="критериев приёмки",
                     units_total=len(criteria))
    wire, error = _run(client, "set_acceptance", acceptance_prompt(document, requirements, hints,
                                                                   fact_lines(document, facts, relations, blocks)),
                       WireAcceptanceReview, record)
    if wire is None:
        return PassResult(record, error=error)
    answered = {check.acceptance_id.strip() for check in wire.checks}
    record.unconfirmed = [f"критерий приёмки {_label(criterion)}" for criterion in criteria
                          if criterion.id not in answered and not (criterion.original_id and criterion.original_id in answered)]
    record.units_checked = len(criteria) - len(record.unconfirmed)
    unclear = sum(check.follows.value != "yes" for check in wire.checks)
    if unclear:
        record.notes.append(f"Критериев, результат которых не выводится из правил или противоречит им: {unclear}.")
    _coverage_note(record)
    candidates = _set_candidates(document, wire.findings, requirements, owners, "set_acceptance")
    record.candidates = len(candidates)
    return PassResult(record, candidates)


_CONTRACT_FACTS = frozenset({"field", "method"})


def _contract_internal(model: RelationshipModel, edge) -> bool:
    """Two interface items linked only because they mention the same interface field or method name.

    Such pairs are the subject of the interface-contract pass (parameters, response fields, status codes, examples); they
    are handed to it instead of the rule-conflict pass, so the pairwise budget goes to links between rules.
    """
    kinds = {model.nodes[edge.a].requirement.kind, model.nodes[edge.b].requirement.kind}
    if kinds != {RequirementKind.INTERFACE}:
        return False
    shared: set[str] = set()
    for reason in edge.reasons:
        if not reason.startswith("общие виды фактов: "):
            return False  # an explicit reference or shared terms make the pair a rule-level link
        shared |= {item.strip() for item in reason.split(": ", 1)[1].split(",")}
    return bool(shared) and shared <= _CONTRACT_FACTS


def partition_pairs(model: RelationshipModel, requirements: list[Requirement]):
    """(pairs for the rule-conflict pass, contract-internal pairs for the interface pass), strongest first."""
    ids = {requirement.id for requirement in requirements
           if requirement.kind not in (RequirementKind.ACCEPTANCE, RequirementKind.BUSINESS_GOAL)}
    edges = [edge for edge in model.edges if edge.a in ids and edge.b in ids]
    contract = [edge for edge in edges if _contract_internal(model, edge)]
    return [edge for edge in edges if edge not in contract], contract


def _pair_line(model: RelationshipModel, edge) -> str:
    return (f"{_label(model.nodes[edge.a].requirement)} ↔ {_label(model.nodes[edge.b].requirement)}: "
            f"{'; '.join(edge.reasons) or 'связь по тексту'}")


def logic_pass(client, document, requirements, model: RelationshipModel, facts, relations, owners) -> PassResult:
    title = "Согласованность правил, чисел, единиц, времени, статусов и терминов"
    rules = [requirement for requirement in requirements
             if requirement.kind not in (RequirementKind.ACCEPTANCE, RequirementKind.BUSINESS_GOAL)]
    if len(rules) < 2:
        return PassResult(_record("set_logic", title, "llm+rules", PassStatus.NOT_APPLICABLE,
                                  reason="Меньше двух требований — сравнивать нечего.", unit_name="пар требований",
                                  units_total=0, units_checked=0))
    candidates_all, contract = partition_pairs(model, requirements)
    edges = candidates_all[:MAX_PAIRS]  # the strongest pairs first (graph order); the rest is disclosed below
    pairs = [_pair_line(model, edge) for edge in edges]
    blocks = {block_id for requirement in requirements for block_id in requirement.block_ids}
    # Stage 5Ж: the pass answers for every candidate pair between rules, not only those it could send; units that
    # were sent but not answered, sent in a failed request, or not sent (beyond MAX_PAIRS) are counted apart.
    record = _record("set_logic", title, "llm+rules", PassStatus.DONE, stage="set_logic", unit_name="пар требований",
                     units_total=len(candidates_all))
    record.units_excluded = len(candidates_all) - len(edges)
    wire, error = _run(client, "set_logic", logic_prompt(document, requirements, pairs,
                                                         fact_lines(document, facts, relations, blocks)),
                       WireLogicReview, record)
    if wire is None:
        record.units_checked, record.units_failed = 0, len(edges)
        return PassResult(record, error=error)
    given = {frozenset((edge.a, edge.b)) for edge in edges}
    answered = {frozenset((check.first.strip(), check.second.strip())) for check in wire.pairs}
    missed = [edge for edge in edges if frozenset((edge.a, edge.b)) not in answered]
    extra_findings = []
    followup_error = None
    followup_failed = False
    if missed:  # one bounded second request, only for the listed pairs the first answer skipped
        followup, followup_error = _run(client, "set_logic_followup",
                                        logic_followup_prompt(document, requirements, [_pair_line(model, edge) for edge in missed]),
                                        WireLogicReview, record)
        if followup is None:
            followup_failed = True
            record.status = PassStatus.DONE  # the first answer stands; the follow-up failure is disclosed, not fatal
            record.notes.append(f"Дозапрос по {len(missed)} парам без ответа не выполнен: {record.reason}")
            record.reason = None
        else:
            before = len(given & answered)
            wire.pairs.extend(followup.pairs)
            extra_findings = followup.findings
            answered = {frozenset((check.first.strip(), check.second.strip())) for check in wire.pairs}
            record.notes.append(f"Пар без ответа в первом запросе: {len(missed)}; дозапрос подтвердил ещё "
                                f"{len(given & answered) - before}.")
    record.units_checked = len(given & answered)
    # pairs the first answer skipped whose follow-up request failed: a failed request, not an unanswered pair
    record.units_failed = sum(frozenset((edge.a, edge.b)) not in answered for edge in edges) if followup_failed else 0
    record.unconfirmed = [f"пара {_label(model.nodes[edge.a].requirement)} ↔ {_label(model.nodes[edge.b].requirement)}"
                          for edge in edges if frozenset((edge.a, edge.b)) not in answered]
    if contract:
        record.notes.append(f"Пар внутри контракта интерфейса, связанных только общими полями или методом: {len(contract)}; "
                            "они переданы проходу «интерфейс» и сверяются там по аспектам контракта, а не попарно.")
    if len(candidates_all) > len(edges):
        hidden = len(candidates_all) - len(edges)
        record.notes.append(f"Пар-кандидатов между правилами найдено {len(candidates_all)}; модели переданы {len(edges)} самых "
                            f"сильных, остальные {hidden} не сопоставлялись попарно (их охватывает только общий анализ набора).")
        record.unconfirmed.append(f"{hidden} пар-кандидатов сверх лимита {MAX_PAIRS} (попарно не сопоставлялись)")
    checked = {entry.dimension for entry in wire.dimensions if entry.checked}
    missing = [DIMENSION_RU[dimension] for dimension in Dimension if dimension not in checked]
    if missing:
        record.notes.append("Модель не отметила проверку измерений: " + ", ".join(missing) + ".")
        record.unconfirmed += [f"измерение «{name}»" for name in missing]
    conflicts = sum(check.relation.value in ("conflict", "unclear") for check in wire.pairs)
    if conflicts:
        record.notes.append(f"Пар с конфликтом или неясным взаимодействием: {conflicts}.")
    _coverage_note(record)
    candidates = _set_candidates(document, [*wire.findings, *extra_findings], requirements, owners, "set_logic")
    record.candidates = len(candidates)
    return PassResult(record, candidates, error=followup_error)


def interface_pass(client, document, requirements, facts: DocumentFacts, owners,
                   model: RelationshipModel | None = None) -> PassResult:
    title = "Контракт интерфейса (API) и его соответствие остальному документу"
    interface_kinds = (RequirementKind.INTERFACE, RequirementKind.INTEGRATION)
    if not facts.has_api and not any(requirement.kind is RequirementKind.INTERFACE for requirement in requirements):
        return PassResult(_record("set_interface", title, "llm+rules", PassStatus.NOT_APPLICABLE,
                                  reason="В документе нет описания интерфейса (методов, параметров, кодов ответа).",
                                  unit_name="аспектов контракта", units_total=0, units_checked=0))
    lines = [f"[{fact.block_id}] метод {fact.method}" + (f" {fact.path}" if fact.path else "") + f" (источник: {fact.source})"
             for fact in facts.methods]
    lines += [f"[{fact.block_id}] поле {fact.name}: тип {fact.type_name or '—'}; ограничение: {fact.constraint or '—'}; "
              f"раздел: {fact.section or '—'}" for fact in facts.fields]
    codes: dict[str, list[int]] = {}
    for block_id, code, _, _ in facts.status_codes:
        codes.setdefault(block_id, []).append(code)
    lines += [f"[{block_id}] коды ответа: {', '.join(str(code) for code in dict.fromkeys(values))}" for block_id, values in codes.items()]
    users = [requirement for requirement in requirements if requirement.kind in interface_kinds]
    lines += [f"{_label(requirement)} опирается на интерфейс: {shorten(requirement.statement, 140)}" for requirement in users]
    record = _record("set_interface", title, "llm+rules", PassStatus.DONE, stage="set_interface",
                     unit_name="аспектов контракта", units_total=len(Aspect))
    contract = partition_pairs(model, requirements)[1] if model is not None else []
    pairs = [_pair_line(model, edge) for edge in contract[:MAX_CONTRACT_PAIRS]]
    if contract:
        record.notes.append(f"Пар элементов контракта с общими полями или методом передано для сверки: {len(pairs)} из "
                            f"{len(contract)} (сверка по аспектам, без отдельного ответа по каждой паре).")
    wire, error = _run(client, "set_interface", interface_prompt(document, requirements, lines[:MAX_FACT_LINES], pairs),
                       WireInterfaceReview, record)
    if wire is None:
        return PassResult(record, error=error)
    reported = {entry.aspect for entry in wire.aspects}
    record.units_checked = len(reported)
    record.unconfirmed = [f"аспект «{ASPECT_RU[aspect]}»" for aspect in Aspect if aspect not in reported]
    problems = [ASPECT_RU[entry.aspect] for entry in wire.aspects if entry.status.value == "problem"]
    if problems:
        record.notes.append("Аспекты с замечаниями: " + ", ".join(problems) + ".")
    _coverage_note(record)
    candidates = _set_candidates(document, wire.findings, requirements, owners, "set_interface")
    record.candidates = len(candidates)
    return PassResult(record, candidates)


_CHOICE_WORDS = frozenset({"да", "нет", "не", "требуется", "применимо", "yes", "no", "n/a", "na", "/", "-", "—", "–"})
_FLOW_ARROW = re.compile(r"→|->|⇒")
MAX_CHECKLIST_ITEMS = 16
MAX_FLOWS = 6


def _is_choice(cell: str) -> bool:
    """An empty answer cell of a checklist («Да / Нет / Не требуется»)."""
    return all(word in _CHOICE_WORDS for word in re.findall(r"[\w/]+|[-—–]", cell.casefold()))


def scope_observations(document: Document, roles: dict) -> list[str]:
    """Deterministic pointers for the completeness pass (no judgement): unanswered items of the document's own checklists or
    templates, and process flows the extraction treated as context. Whether a topic is needed is decided by the model and
    then by the critic; code only makes sure these places are looked at."""
    lines: list[str] = []
    for block in document.blocks:
        if roles.get(block.id) is not BlockRole.TEMPLATE or block.kind not in (BlockKind.TABLE_ROW, BlockKind.LIST_ITEM):
            continue
        cells = block.cells if block.cells else [re.sub(r"^\s*\[[ xX]?\]\s*", "", block.text)]
        named = [" ".join(cell.replace("**", "").split()) for cell in cells if cell.strip() and not _is_choice(cell)]
        if not named or len(named[0].split()) < 3:
            continue
        note = f"; примечание в шаблоне: «{shorten(named[-1], 120)}»" if len(named) > 1 else ""
        lines.append(f"[{block.id}] пункт чек-листа или шаблона документа без ответа: «{shorten(named[0], 160)}»{note}")
        if len(lines) >= MAX_CHECKLIST_ITEMS:
            break
    flows = [block for block in document.blocks if roles.get(block.id) is BlockRole.CONTEXT and _FLOW_ARROW.search(block.text)]
    lines += [f"[{block.id}] описание процесса или схемы (выделение отнесло его к контексту): «{shorten(' '.join(block.text.split()), 200)}»"
              for block in flows[:MAX_FLOWS]]
    return lines


def coverage_pass(client, document, requirements, model: RelationshipModel, uncovered: list[SourceSpan],
                  observations: list[str], owners, scope_items: list[str] | None = None) -> PassResult:
    title = "Полнота, прослеживаемость и критерии набора"
    criteria = [requirement for requirement in requirements if requirement.kind is RequirementKind.ACCEPTANCE]
    hints = list(observations)
    if criteria:
        checked = {RequirementKind.FUNCTIONAL, RequirementKind.DATA, RequirementKind.INTEGRATION, RequirementKind.INTERFACE}
        for requirement in requirements:
            if requirement.kind in checked and not model.related(requirement.id, limit=1, kinds={RequirementKind.ACCEPTANCE}):
                hints.append(f"{_label(requirement)}: по общим терминам не связано ни с одним критерием приёмки.")
    hints += [f"[{span.block_id}] текст с обязательством, не выделенный как требование: «{shorten(span.quote, 120)}»"
              for span in uncovered[:10]]
    record = _record("set_review", title, "llm", PassStatus.DONE, stage="set_review", unit_name="критериев набора",
                     units_total=len(SET_IDS))
    if scope_items:
        record.notes.append(f"Программа указала проходу места для проверки объёма: {len(scope_items)} (пункты чек-листа или "
                            "шаблона без ответа, описания процессов); нужна ли тема для этого документа, решает проверка.")
    wire, error = _run(client, "set_review", set_review_prompt(document, requirements, hints, scope_items), WireSetReview,
                       record)
    if wire is None:
        assessments = [CriterionAssessment(criterion=criterion, status=Status.UNCERTAIN, note=NOT_REVIEWED_NOTE)
                       for criterion in SET_IDS]
        checks = [ScopeCheck(block_id=block_id, location=_where(document, block_id), item=item, applicable="unclear",
                             status="not_answered", note="Проход полноты не выполнен.")
                  for block_id, item in _scope_places(scope_items)]
        return PassResult(record, assessments=assessments, error=error, scope_checks=checks)
    proposed = {entry.criterion.value: entry for entry in wire.assessments}
    record.units_checked = len(proposed)
    missing = [criterion for criterion in SET_IDS if criterion not in proposed]
    if missing:
        record.notes.append("Критерии набора без оценки модели: " + ", ".join(missing) + ".")
        record.unconfirmed = [f"критерий набора «{criterion_title(criterion)}»" for criterion in missing]
    assessments = [
        CriterionAssessment(criterion=criterion, status=Status.UNCERTAIN,
                            model_status=proposed[criterion].status if criterion in proposed else None,
                            note=(proposed[criterion].note.strip() or None) if criterion in proposed else NOT_REVIEWED_NOTE)
        for criterion in SET_IDS
    ]
    checks, gaps = _scope_checks(document, scope_items, wire, record)
    _coverage_note(record)
    candidates = _set_candidates(document, [*wire.findings, *gaps], requirements, owners, "set_review")
    record.candidates = len(candidates)
    return PassResult(record, candidates, assessments, scope_checks=checks)


_SCOPE_LINE = re.compile(r"^\[(B\d{3,4})\]\s*(.*)$", re.S)


def _scope_places(scope_items: list[str] | None) -> list[tuple[str, str]]:
    places = []
    for line in scope_items or []:
        match = _SCOPE_LINE.match(line)
        if match:
            places.append((match.group(1), match.group(2).strip()))
    return places


def _where(document: Document, block_id: str) -> str:
    block = document.block(block_id)
    return block.location() if block is not None else block_id


def _scope_quote(block: Block) -> str:
    """A fragment of the place itself, as it appears in the source (the first named cell of a checklist row)."""
    cells = block.cells if block.cells else [re.sub(r"^\s*\[[ xX]?\]\s*", "", block.text)]
    named = [" ".join(cell.replace("**", "").split()) for cell in cells if cell.strip() and not _is_choice(cell)]
    return shorten(named[0] if named else " ".join(block.text.split()), 150).rstrip("…").strip()


def _scope_checks(document: Document, scope_items: list[str] | None, wire: WireSetReview,
                  record: AnalysisPass) -> tuple[list[ScopeCheck], list[WireSetFinding]]:
    """One record per place given to the pass; a needed but uncovered place without a finding of its own becomes an
    omission candidate citing the place (it then goes through the critic like any other candidate)."""
    places = _scope_places(scope_items)
    if not places:
        return [], []
    answers = {item.block_id.strip().strip("[]"): item for item in wire.scope_items}
    cited = {evidence.block_id.strip().strip("[]") for finding in wire.findings for evidence in finding.evidence}
    checks, gaps, unanswered = [], [], []
    for block_id, item in places:
        answer = answers.get(block_id)
        if answer is None:
            unanswered.append(f"пункт объёма ({_where(document, block_id)}) без оценки")
            checks.append(ScopeCheck(block_id=block_id, location=_where(document, block_id), item=item,
                                     applicable="unclear", status="not_answered", note="Модель не дала оценку."))
            continue
        checks.append(ScopeCheck(block_id=block_id, location=_where(document, block_id), item=item,
                                 applicable=answer.applicable.value, status=answer.status.value, note=answer.note.strip()))
        block = document.block(block_id)
        if answer.status.value == "gap" and answer.applicable.value != "no" and block_id not in cited and block is not None:
            gaps.append(WireSetFinding(
                criterion="set_complete", type="omission", severity="major",
                title=f"Тема пункта не раскрыта в документе: «{shorten(_scope_quote(block), 90)}»",
                explanation=(answer.note.strip() or "Проход полноты счёл тему нужной для объёма документа, но в документе "
                             "она не раскрыта.") + " (Кандидат составлен программой по оценке пункта проходом полноты.)",
                evidence=[WireEvidence(block_id=block_id, quote=_scope_quote(block))],
                inspected_scope="весь документ (проверка полноты по пунктам чек-листа и описаниям процессов)",
                confidence=0.6))
    answered = len(places) - len(unanswered)
    counts = {status: sum(check.status == status for check in checks) for status in ("covered", "gap", "not_needed")}
    record.notes.append(f"Пункты объёма (чек-лист, шаблон, процессы): оценено {answered} из {len(places)}; раскрыто "
                        f"{counts['covered']}, пробел {counts['gap']}, не требуется {counts['not_needed']}."
                        + (f" Кандидатов-пропусков составлено программой: {len(gaps)}." if gaps else ""))
    record.unconfirmed += unanswered
    return checks, gaps


def settle_statuses(reviews: list[RequirementReview], set_assessments: list[CriterionAssessment],
                    published: list[Finding]) -> None:
    """Final statuses come from PUBLISHED findings; the model's own status is only a starting point.

    A defect makes the criterion FAIL (UNCERTAIN if the model itself reported low confidence); a question makes
    it UNCERTAIN; a recommendation does not change the status. Stage 5И: a defect the critic supported only in part,
    whose refuted or unproven part could not be separated (`unconfirmed_parts`), makes it UNCERTAIN, not FAIL.
    """

    def settle(assessment: CriterionAssessment, findings: list[Finding], reviewed: bool) -> None:
        assessment.finding_ids = [finding.id for finding in findings]
        relevant = [finding for finding in findings if finding.category is not Category.RECOMMENDATION]
        if relevant:
            confident = any(finding.category is Category.DEFECT and not finding.unconfirmed_parts
                            and (finding.confidence is None or finding.confidence >= LOW_CONFIDENCE) for finding in relevant)
            assessment.status = Status.FAIL if confident else Status.UNCERTAIN
        elif not reviewed or assessment.model_status is None:
            assessment.status = Status.UNCERTAIN
        elif assessment.model_status in (Status.FAIL, Status.UNCERTAIN):
            assessment.status = Status.UNCERTAIN
            assessment.note = f"{assessment.note} {NO_PROOF_NOTE}" if assessment.note else NO_PROOF_NOTE
        else:
            assessment.status = assessment.model_status

    def covers(finding: Finding, scope: str, criterion: str, requirement_id: str | None) -> bool:
        """A published finding speaks for a criterion directly, or through a candidate folded into it (`merged`)."""
        entries = [(finding.scope.value, finding.criterion, finding.requirement_ids)]
        entries += [(item.scope.value, item.criterion, item.requirement_ids) for item in finding.merged]
        return any(entry_scope == scope and entry_criterion == criterion
                   and (requirement_id is None or requirement_id in requirement_ids)
                   for entry_scope, entry_criterion, requirement_ids in entries)

    for review in reviews:
        for assessment in review.assessments:
            matching = [finding for finding in published
                        if covers(finding, "requirement", assessment.criterion, review.requirement_id)]
            settle(assessment, matching, review.reviewed)
    for assessment in set_assessments:
        matching = [finding for finding in published if covers(finding, "set", assessment.criterion, None)]
        settle(assessment, matching, assessment.model_status is not None)


WHOLE_ID = "whole_document"
WHOLE_TITLE = "Целостное чтение документа одним запросом (дополнительный источник кандидатов)"
_CONFLICT = ("contradiction", "inconsistency")


def whole_document_pass(client, document, requirements, owners) -> PassResult:
    """Stage 5П. One request reads the whole document and reports every defect it sees (the request of the benchmark's
    single-pass baseline, unchanged). Its claims are CANDIDATES like those of any other pass: the same quotation
    verification, then the semantic critic with the materiality protocol, then the repeat check.

    Why it exists: on the fixed comparison and on both prospective documents this request found every labelled defect,
    while the focused passes missed one that no pass had generated (the critic cannot confirm what it never sees). The
    focused passes are kept: they produce the per-requirement and per-set assessments the report has to show."""
    record = _record(WHOLE_ID, WHOLE_TITLE, "llm", PassStatus.DONE, stage="set_whole", unit_name="документов",
                     units_total=1, units_checked=0)
    wire, error = _run(client, "set_whole", baseline_prompt(document), WireBaseline, record)
    if wire is None:
        return PassResult(record, error=error)
    record.units_checked = 1
    by_id = {requirement.id: requirement for requirement in requirements}
    found = []
    for item in wire.findings:
        finding = Finding(scope=Scope.SET, criterion=item.criterion.value, type=item.type, severity=item.severity,
                          title=" ".join(item.title.split()), explanation=" ".join(item.explanation.split()),
                          impact=item.impact.strip() or None, suggestion=item.suggestion.strip() or None,
                          confidence=item.confidence,
                          evidence=[verify_evidence(document, evidence) for evidence in item.evidence])
        finding = _finalise(document, finding, by_id, owners)
        finding.found_by = WHOLE_ID
        individual = finding.criterion in INDIVIDUAL_IDS
        if individual and finding.requirement_ids and item.scope is BaselineScope.REQUIREMENT:
            finding.scope = Scope.REQUIREMENT  # the requirements that own the cited blocks
        elif individual:  # a claim about several places or about text outside the requirements: a set-level criterion
            fallback = "set_consistent" if finding.type.value in _CONFLICT else "set_complete"
            finding.criterion = fallback if fallback in SET_IDS else SET_IDS[0]
        found.append(finding)
    record.candidates = len(found)
    record.notes.append(f"Кандидатов от целостного чтения: {len(found)}; каждый проходит ту же проверку цитат, "
                        "семантическую проверку и проверку повторов, что и кандидаты остальных проходов.")
    return PassResult(record, found)
