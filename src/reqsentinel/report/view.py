"""Format-neutral report structure shared by the HTML and PDF renderers.

It is built from the same validated `AnalysisRun` as the Markdown report, in the same section order and with the same
wording helpers, so all formats state the same facts. Texts here are PLAIN: each renderer escapes them for its own
format. Quotations are always `SourceSpan.quote`, i.e. cut from the source document.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..models import AnalysisRun, Assurance, BlockRole, Category, Finding, PassStatus, Readiness, RunMode, Status
from ..pipeline.decide import decision_queue
from ..rubric import ALL, INDIVIDUAL, SET, title
from ..textnorm import shorten
from .markdown import (
    ASSURANCE_RU,
    ASSURANCE_SHORT_RU,
    CATEGORY_RU,
    CRITIC_STEP,
    KEY_TYPES,
    KIND_RU,
    METHOD_RU,
    NO_CRITIC_STEP,
    PARTIAL_STATUS_RU,
    ROLE_RU,
    SCOPE_HEADER,
    SEMANTIC_RU,
    SEVERITY_RU,
    STATUS_MARK,
    STATUS_RU,
    TYPE_RU,
    VERDICT_RU,
    VERIFICATION_RU,
    _usage_rows,
    completion_text,
    defect_count_line,
    generation_text,
    limitations,
    merged_text,
    queue_text,
    repeat_step,
    scope_rows,
)

_MARKUP = re.compile(r"\*\*|`")
PASS_STATUS_PLAIN = {PassStatus.DONE: "выполнен", PassStatus.NOT_APPLICABLE: "неприменим", PassStatus.FAILED: "не выполнен",
                     PassStatus.SKIPPED: "пропущен"}
VERDICT_TONE = {Readiness.READY: "ok", Readiness.READY_WITH_CONDITIONS: "warn", Readiness.NOT_READY: "danger",
                Readiness.INCOMPLETE: "muted"}
ASSURANCE_TONE = {Assurance.ESTABLISHED_BY_RULE: "ok", Assurance.CRITIC_SUPPORTED: "ok", Assurance.UNVERIFIED: "warn",
                  Assurance.REJECTED: "muted"}
SEVERITY_TONE = {"critical": "danger", "major": "warn", "minor": "info", "info": "muted"}


def plain(text: str | None) -> str:
    """Wording helpers shared with the Markdown report may carry ** and ` — the neutral structure has no markup."""
    return " ".join(_MARKUP.sub("", text or "").split())


@dataclass
class Para:
    text: str
    tone: str = ""  # "" | "muted" | "lead" | "strong"


@dataclass
class Callout:
    text: str
    tone: str = "info"  # info | warn | danger | ok | muted
    label: str | None = None


@dataclass
class Bullets:
    items: list[str]
    ordered: bool = False


@dataclass
class Table:
    header: list[str]
    rows: list[list[str]]
    widths: list[float] | None = None  # relative column widths
    small: bool = False


@dataclass
class Quote:
    text: str
    location: str


@dataclass
class Sub:
    text: str
    anchor: str | None = None


@dataclass
class Card:
    anchor: str
    title: str
    badges: list[tuple[str, str]]  # (text, tone)
    fields: list[tuple[str, str]]
    quotes: list[Quote] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass
class Section:
    anchor: str
    title: str
    blocks: list = field(default_factory=list)


@dataclass
class ReportView:
    title: str
    document_name: str
    mode: str
    live: bool
    provenance: str | None
    verdict: str
    verdict_tone: str
    header_line: str
    sections: list[Section]


def _req_label(run: AnalysisRun, requirement_id: str) -> str:
    for requirement in run.requirements:
        if requirement.id == requirement_id:
            return f"{requirement.id} ({requirement.original_id})" if requirement.original_id else requirement.id
    return requirement_id


def _source(finding: Finding) -> str:
    if finding.rule_id:
        return f"правило {finding.rule_id}"
    return {"review_each": "проверка требования", "set_acceptance": "проход «критерии приёмки»", "set_logic": "проход «согласованность»",
            "set_interface": "проход «интерфейс»", "set_review": "проход «полнота набора»"}.get(finding.found_by or "", "модель")


def _ref(finding: Finding) -> str:
    label = SEVERITY_RU[finding.severity.value] if finding.category is Category.DEFECT else (
        f"вопрос, приоритет: {SEVERITY_RU[finding.severity.value]}" if finding.category is Category.QUESTION else "рекомендация")
    if finding.assurance is Assurance.UNVERIFIED:
        label += ", не проверено"
    return f"{finding.id} [{label}] {finding.title}"


def _places(finding: Finding) -> str:
    return "; ".join(dict.fromkeys(span.location for span in finding.verified_spans))


def _badges(finding: Finding) -> list[tuple[str, str]]:
    badges = [(CATEGORY_RU[finding.category], "info")]
    if finding.category is Category.DEFECT:
        badges.append((SEVERITY_RU[finding.severity.value], SEVERITY_TONE[finding.severity.value]))
    else:
        badges.append((f"приоритет — {SEVERITY_RU[finding.severity.value]}", "muted"))
    badges.append((ASSURANCE_SHORT_RU[finding.assurance], ASSURANCE_TONE[finding.assurance]))
    return badges


def finding_card(run: AnalysisRun, finding: Finding) -> Card:
    requirements = ", ".join(_req_label(run, req_id) for req_id in finding.requirement_ids) or "набор в целом"
    fields = [
        ("Доказанность", ASSURANCE_RU[finding.assurance]),
        ("Критерий", title(finding.criterion)),
        ("Тип", TYPE_RU.get(finding.type.value, finding.type.value)),
        ("Уровень", "набор требований" if finding.scope.value == "set" else "отдельное требование"),
        ("Источник", _source(finding)),
        ("Требования", requirements),
        *([("Та же проблема найдена также как", merged_text(finding) + " — объединено, цитаты перенесены")]
          if merged_text(finding) else []),
        ("В чём суть", finding.explanation),
    ]
    if finding.inspected_scope:
        fields.append(("Где искали недостающее", finding.inspected_scope))
    if finding.impact:
        fields.append(("Чем грозит", finding.impact))
    if finding.suggestion:
        fields.append(("Предложение по исправлению (вариант агента)", finding.suggestion))
    if finding.severity_basis:
        fields.append(("Почему такая критичность", finding.severity_basis))
    if finding.semantic is not None:
        check = finding.semantic
        fields.append(("Семантическая проверка", f"{SEMANTIC_RU[check.verdict]} ({METHOD_RU.get(check.method, check.method)})"
                       + (f". {check.reasoning}" if check.reasoning else "")))
    confidence = f"; уверенность, указанная моделью, {finding.confidence:.2f} (не вероятность)" if finding.confidence is not None else ""
    fields.append(("Проверка цитат", VERIFICATION_RU[finding.verification.value] + confidence))
    quotes = [Quote(shorten(span.quote, 600), span.location) for span in finding.verified_spans]
    notes = list(finding.verification_notes)
    if finding.semantic is not None:
        notes += [f"Учтённый текст документа: «{shorten(item.span.quote, 200)}» — {item.span.location}"
                  for item in finding.semantic.counter_evidence if item.span]
    return Card(anchor=f"f-{finding.id}", title=f"{finding.id}. {finding.title}", badges=_badges(finding), fields=fields,
                quotes=quotes, notes=notes)


def _passes_table(run: AnalysisRun) -> Table | Para:
    if not run.passes:
        return Para("Охват проходов не записан: прогон сделан версией агента, которая ещё не вела учёт проходов.", "muted")
    rows = []
    for record in run.passes:
        reach = (f"{record.units_checked} из {record.units_total} {record.unit_name}" if record.units_total is not None
                 and record.unit_name else "—")
        note = " ".join(filter(None, [record.reason, *record.notes])) or "—"
        status = PARTIAL_STATUS_RU if record.status is PassStatus.DONE and record.unconfirmed else PASS_STATUS_PLAIN[record.status]
        rows.append([record.title, record.method, status, reach, str(record.candidates), note])
    return Table(["Проход", "Метод", "Статус", "Охват", "Кандидатов", "Примечание"], rows, [3, 1.1, 1.2, 1.8, 1, 3.4], small=True)


def build_view(run: AnalysisRun, note: str | None = None) -> ReportView:
    summary = run.summary
    readiness = run.readiness
    p = run.passport
    by_id = {finding.id: finding for finding in run.findings}
    found = [finding for finding in run.findings if finding.category is Category.DEFECT]
    advice = [finding for finding in run.findings if finding.category is Category.RECOMMENDATION]
    severity = summary.findings_by_severity
    sections: list[Section] = []

    # 1. passport -------------------------------------------------------------------------------------------------
    document = run.document
    volume = f"{document.line_count} строк" if document.line_count else f"{document.pages} стр."
    version = p.agent_version + (f", коммит {p.git_commit}" + (" + незакоммиченные изменения" if p.git_dirty else "")
                                 if p.git_commit else " (запуск вне Git-репозитория, коммит недоступен)")
    rows = [
        ("Документ", p.document_name + (f" — «{p.document_title}»" if p.document_title else "")),
        ("SHA-256 входного файла", p.document_sha256),
        ("Формат и объём", f"{p.document_format}, {volume}, {document.size_bytes} байт, блоков текста: {len(document.blocks)}"),
        ("Дата и время прогона", f"{p.started_at} — {p.finished_at or '—'} ({p.duration_s} с)"),
        ("Модель", f"{p.provider}, основная {p.model}; фактически отвечали: {', '.join(p.model_versions) or '—'}"),
        *([("Параметры генерации", generation_text(p))] if generation_text(p) else []),
        ("Режим", str(p.mode)),
        ("Агент", f"{p.agent_name}, версия {version}"),
        *([("Отпечаток движка анализа", p.engine_fingerprint)] if p.engine_fingerprint else []),
        ("Версия рубрики критериев", p.rubric_version),
        ("Идентификатор прогона", p.run_id),
        ("Статус завершения", completion_text(run)),
        *[(name, plain(value)) for name, value in _usage_rows(run)],
    ]
    blocks: list = []
    if p.mode is not RunMode.LIVE:
        blocks.append(Callout(f"Отчёт сформирован в режиме {p.mode}: это не результат живого обращения к LLM и он не может "
                              "сдаваться как итоговый отчёт агента.", "danger", "Внимание"))
    blocks.append(Table(["Параметр", "Значение"], [list(row) for row in rows], [1.3, 3.7]))
    blocks += [Callout(f"Предупреждение при чтении документа: {warning}", "warn") for warning in document.warnings]
    sections.append(Section("passport", "1. Паспорт прогона", blocks))

    # 2. short conclusion -----------------------------------------------------------------------------------------
    counts = (f"Требований выделено: {summary.requirements_total}. {defect_count_line(summary)} Вопросов владельцу: "
              f"{summary.questions_total}. Рекомендаций: {summary.recommendations_total}. Отклонённых кандидатов: "
              f"{summary.candidates_rejected}.")
    sections.append(Section("summary", "2. Краткий вывод", [
        Callout(VERDICT_RU[readiness.verdict] + ".", VERDICT_TONE[readiness.verdict], "Вывод"),
        Bullets(list(readiness.reasons)), Para(counts)]))

    # 3. extraction -----------------------------------------------------------------------------------------------
    rows = []
    for requirement in run.requirements:
        places = "; ".join(dict.fromkeys(span.location for span in requirement.spans))
        quote = " ⏎ ".join(shorten(span.quote, 140) for span in requirement.spans[:3])
        if len(requirement.spans) > 3:
            quote += f" ⏎ … (+{len(requirement.spans) - 3} блок.)"
        rows.append([requirement.id, requirement.original_id or "—", KIND_RU.get(requirement.kind.value, requirement.kind.value),
                     requirement.statement, places, quote])
    roles: dict[BlockRole, int] = {}
    for role in run.block_roles.values():
        roles[role] = roles.get(role, 0) + 1
    coverage = ", ".join(f"{ROLE_RU[role]} — {count}" for role, count in sorted(roles.items(), key=lambda item: -item[1]))
    coverage = f"из них {coverage}" if coverage else "роли блоков не определены, потому что требования не выделены"
    blocks = [Para("Идентификатор в отчёте присваивает агент по порядку в документе. Идентификатор в документе указан, только "
                   "если он есть в исходном тексте; для остальных требований сохранена цитата.", "muted"),
              Table(["ID в отчёте", "ID в документе", "Тип", "Краткая формулировка", "Место", "Цитата из документа"], rows,
                    [0.85, 0.9, 1.3, 2.4, 1.0, 3.0], small=True),
              Para(f"Покрытие текста: всего блоков {summary.blocks_total}; {coverage}.")]
    unclassified = [block for block in document.blocks if run.block_roles.get(block.id) is BlockRole.UNCLASSIFIED]
    if unclassified:
        listed = "; ".join(f"{block.location()}: «{shorten(block.text, 60)}»" for block in unclassified[:15])
        blocks.append(Para(f"Блоки, которые модель не отнесла ни к требованиям, ни к вспомогательному тексту "
                           f"({len(unclassified)}): {listed}."))
    if run.uncovered_normative:
        listed = "; ".join(f"{span.location}: «{shorten(span.quote, 90)}»" for span in run.uncovered_normative[:12])
        blocks.append(Callout(f"Текст с формулировкой обязательства, который не вошёл ни в одно требование "
                              f"({len(run.uncovered_normative)}; найден программно, проверьте вручную): {listed}.", "warn"))
    sections.append(Section("extraction", "3. Как агент нарезал требования", blocks))

    # 4. each requirement -----------------------------------------------------------------------------------------
    reviews = {review.requirement_id: review for review in run.reviews}
    rows = []
    for requirement in run.requirements:
        review = reviews.get(requirement.id)
        marks = [STATUS_MARK[assessment.status] for assessment in review.assessments] if review else ["?"] * len(INDIVIDUAL)
        ids = sorted({finding_id for assessment in (review.assessments if review else []) for finding_id in assessment.finding_ids})
        rows.append([_req_label(run, requirement.id), *marks, ", ".join(ids) or "—"])
    blocks = [Para("Обозначения: ✓ — критерий выполнен; ✗ — дефект подтверждён цитатой; ? — нужен ответ владельца, или модель "
                   "отметила проблему без подтверждённого доказательства; — — критерий неприменим.", "muted"),
              Table(["Требование", *[criterion.short for criterion in INDIVIDUAL], "Замечания"], rows,
                    [1.15, *[0.76] * len(INDIVIDUAL), 0.95], small=True)]
    for requirement in run.requirements:
        review = reviews.get(requirement.id)
        blocks.append(Sub(f"{_req_label(run, requirement.id)}. {shorten(requirement.statement, 110)}", f"r-{requirement.id}"))
        blocks += [Quote(shorten(span.quote, 600), span.location) for span in requirement.spans]
        if review is None or not review.reviewed:
            blocks.append(Para("Проверка не выполнена: модель не вернула оценку по этому требованию.", "muted"))
            continue
        problems = [assessment for assessment in review.assessments
                    if assessment.status in (Status.FAIL, Status.UNCERTAIN) or assessment.finding_ids]
        if not problems:
            blocks.append(Para("Нарушений по критериям не выявлено.", "muted"))
            continue
        items = []
        for assessment in problems:
            if assessment.finding_ids:
                for finding_id in assessment.finding_ids:
                    finding = by_id[finding_id]
                    items.append(f"{title(assessment.criterion)} — {STATUS_RU[assessment.status]}. {_ref(finding)}. {_places(finding)}")
            else:
                items.append(f"{title(assessment.criterion)} — {STATUS_RU[assessment.status]}. {assessment.note or ''}".strip())
        blocks.append(Bullets(items))
    sections.append(Section("requirements", "4. Проверка каждого требования", blocks))

    # 5. the set --------------------------------------------------------------------------------------------------
    blocks = [Para("Набор проверяется несколькими целевыми проходами; программа заранее подбирает пары требований и факты "
                   "(числа, сроки, статусы, поля интерфейса), которые нужно сопоставить. Охват каждого прохода записан — "
                   "пропущенный проход виден в таблице и делает анализ незавершённым.", "muted"), _passes_table(run)]
    rows = [[title(assessment.criterion), f"{STATUS_MARK[assessment.status]} {STATUS_RU[assessment.status]}",
             assessment.note or "—", ", ".join(assessment.finding_ids) or "—"] for assessment in run.set_assessments]
    if rows:
        blocks.append(Table(["Критерий набора", "Результат", "Комментарий", "Замечания"], rows, [1.6, 1.2, 3.4, 1.0], small=True))
    set_items = [finding for finding in run.findings if finding.scope.value == "set"]
    if set_items:
        blocks.append(Para("Замечания, видимые только при сопоставлении разных мест документа:", "strong"))
        blocks.append(Bullets([f"{_ref(finding)} ({TYPE_RU.get(finding.type.value, finding.type.value)}; {_source(finding)}). "
                               f"{_places(finding)}" for finding in set_items]))
    elif run.set_assessments:
        blocks.append(Para("Нарушений на уровне набора не подтверждено."))
    sections.append(Section("set", "5. Проверка всего набора требований", blocks))

    # 6. summary --------------------------------------------------------------------------------------------------
    rows = [
        ["Требований выделено", str(summary.requirements_total)],
        ["Требований с опубликованными дефектами", str(summary.requirements_with_violations)],
        ["Дефектов с подтверждёнными цитатами", str(summary.findings_total)],
        ["— доказано программно / подтверждено критиком", f"{summary.defects_established} / {summary.defects_critic_supported}"],
        ["— не проверено семантически (кандидаты)", str(summary.defects_unverified)],
        ["— на уровне отдельных требований", str(summary.findings_requirement_scope)],
        ["— на уровне набора", str(summary.findings_set_scope)],
        ["Критичных / существенных / незначительных",
         f"{severity.get('critical', 0)} / {severity.get('major', 0)} / {severity.get('minor', 0)}"],
        ["Вопросов владельцу / рекомендаций", f"{summary.questions_total} / {summary.recommendations_total}"],
        ["Кандидатов всего / отклонено проверкой", f"{summary.candidates_total} / {summary.candidates_rejected}"],
        ["Цитат проверено / подтверждено исходным текстом", f"{summary.evidence_total} / {summary.evidence_verified}"],
    ]
    key_rows = []
    for label, types in KEY_TYPES:
        ids = [finding.id for finding in found if finding.type.value in types]
        key_rows.append([label, str(len(ids)), ", ".join(ids) or "—"])
    blocks = [Table(["Показатель", "Значение"], rows, [3.2, 1.8]),
              Table(["Ключевой тип дефекта", "Количество", "Замечания"], key_rows, [2.4, 1.0, 2.6])]
    if summary.findings_by_type:
        types = ", ".join(f"{TYPE_RU.get(name, name)} — {count}"
                          for name, count in sorted(summary.findings_by_type.items(), key=lambda item: -item[1]))
        blocks.append(Para(f"Все дефекты по типам: {types}."))
    critical = [by_id[finding_id] for finding_id in summary.critical_finding_ids]
    blocks.append(Para("Критичные дефекты:", "strong"))
    blocks.append(Bullets([f"{_ref(finding)} — {TYPE_RU.get(finding.type.value, finding.type.value)}; {_places(finding)}."
                           for finding in critical] or ["Критичных дефектов не подтверждено."]))
    sections.append(Section("totals", "6. Сводка", blocks))

    # 7. verdict --------------------------------------------------------------------------------------------------
    blocks = [Callout(VERDICT_RU[readiness.verdict] + ".", VERDICT_TONE[readiness.verdict], "Итог"), Bullets(list(readiness.reasons))]
    if readiness.fix_first:
        blocks.append(Para("Что исправить в первую очередь:", "strong"))
        items = []
        for finding_id in readiness.fix_first:
            finding = by_id[finding_id]
            action = f" {finding.suggestion}" if finding.suggestion else ""
            items.append(f"{_ref(finding)} ({_places(finding)}).{action}")
        blocks.append(Bullets(items, ordered=True))
    sections.append(Section("verdict", "7. Итог", blocks))

    # appendices --------------------------------------------------------------------------------------------------
    blocks = [Para("У каждого дефекта указана доказанность: «доказано программно», «подтверждено независимым критиком» или "
                   "«не проверено семантически». Непроверенный дефект — кандидат, а не подтверждённый дефект.", "muted")]
    blocks += [finding_card(run, finding) for finding in found] or [Para("Подтверждённых нарушений нет.")]
    sections.append(Section("app-a", "Приложение А. Дефекты с подтверждёнными цитатами", blocks))

    queue = decision_queue(run.findings)
    blocks = [Para("Всё, что должен сделать владелец документа или аналитик: решить вопрос или исправить дефект, — по "
                   "убыванию важности (серьёзность, затем охват последствий). Варианты — предложения агента, а не принятые "
                   "решения. Вопрос, повторяющий уже заданный о том же месте, указан при нём, а не отдельно.", "muted")]
    for number, (finding, related) in enumerate(queue, start=1):
        question = finding.owner_question
        text = question.question if question else queue_text(finding)
        also = f"; тот же вопрос возникает в {', '.join(item.id for item in related)}" if related else ""
        blocks.append(Sub(f"{number}. {text} (к {finding.id}, {CATEGORY_RU[finding.category]}, важность — "
                          f"{SEVERITY_RU[finding.severity.value]}{also})"))
        items = []
        if finding.category is Category.QUESTION or not question:
            items.append(f"Суть: {finding.explanation}")
        if not question and finding.suggestion:
            items.append(f"Предложение агента: {finding.suggestion}")
        if question and question.why_it_matters:
            items.append(f"Почему важно: {question.why_it_matters}")
        if question:
            items += [f"Вариант {index}: {option}" for index, option in enumerate(question.options, start=1)]
            if question.acceptance_scenario:
                items.append(f"Сценарий приёмки для закрепления решения: {question.acceptance_scenario}")
        if finding.category is Category.QUESTION and finding.semantic and finding.semantic.reasoning:
            items.append(f"Почему это вопрос, а не дефект: {finding.semantic.reasoning}")
        if items:
            blocks.append(Bullets(items))
        blocks += [Quote(shorten(span.quote, 300), span.location) for span in finding.verified_spans]
    if not queue:
        blocks.append(Para("Вопросов нет."))
    sections.append(Section("app-b", "Приложение Б. Очередь решений для владельца требований", blocks))

    blocks = [finding_card(run, finding) for finding in advice] or [Para("Рекомендаций нет.")]
    sections.append(Section("app-c", "Приложение В. Рекомендации (необязательные улучшения)", blocks))

    blocks = [Para(f"Кандидатов всего: {summary.candidates_total}. Опубликовано: {len(run.findings)}. Отклонено: "
                   f"{summary.candidates_rejected}. Отклонённые кандидаты не считаются дефектами и приведены для прозрачности: "
                   "цитата не найдена в исходнике, текст документа опровергает утверждение, доказательств недостаточно или "
                   "это дубликат.", "muted")]
    if run.rejected_findings:
        blocks.append(Table(["№", "Кандидат", "Источник", "Требования", "Причина отклонения"],
                            [[finding.id, finding.title, _source(finding), ", ".join(finding.requirement_ids) or "—",
                              " ".join(finding.verification_notes) or "—"] for finding in run.rejected_findings],
                            [0.7, 2.2, 1.3, 1.1, 3.7], small=True))
    sections.append(Section("app-d", "Приложение Г. Отклонённые и неподтверждённые кандидаты", blocks))

    unproven = sum(assessment.status is Status.UNCERTAIN and not assessment.finding_ids
                   for review in run.reviews for assessment in review.assessments)
    not_checked = [finding.id for finding in run.findings if finding.assurance is Assurance.UNVERIFIED]
    sections.append(Section("app-e", "Приложение Д. Покрытие анализа и ограничения", [
        _passes_table(run),
        *([Para("Пункты собственного чек-листа или шаблона документа без ответа и описания процессов, которые программа "
                "передала проходу полноты, с его явной оценкой: нужна ли тема для объёма этого документа и раскрыта ли она."),
           Table(SCOPE_HEADER, scope_rows(run), [1.0, 2.0, 0.9, 0.9, 2.4, 0.9], small=True)] if run.scope_checks else []),
        Bullets([f"Статусов «требует уточнения» без подтверждённого замечания: {unproven}.",
                 f"Опубликованных замечаний без семантической проверки: {len(not_checked)}"
                 + (f" ({', '.join(not_checked)})." if not_checked else "."),
                 f"Текста с формулировкой обязательства вне выделенных требований: {len(run.uncovered_normative)}.",
                 limitations(run)])]))

    rows = [[criterion.title, "требование" if criterion.scope == "requirement" else "набор", "; ".join(criterion.sources),
             ALL[criterion.id].meaning] for criterion in (*INDIVIDUAL, *SET)]
    blocks = [Para("Названия критериев взяты из перечней ISO/IEC/IEEE 29148:2018 (п. 5.2.5 — отдельное требование, п. 5.2.6 — "
                   "набор требований) и IEEE Std 830-1998 (п. 4.3). Формулировки — рабочая трактовка агента, а не цитаты "
                   "стандартов; отчёт не является сертификацией соответствия стандартам."),
              Table(["Критерий", "Уровень", "Источник перечня", "Что проверяется"], rows, [1.6, 0.9, 1.6, 3.9], small=True),
              Para("Как получен отчёт: документ разобран на блоки с номерами строк (страниц); программа извлекла факты; модель "
                   "выделила требования, программа проверила каждое место и идентификатор; модель оценила каждое требование "
                   "по 9 критериям; набор проверен целевыми проходами; детерминированные правила проверили арифметику, ссылки, "
                   "коды ответа, типы, единицы и статусы; каждая цитата проверена по исходнику; "
                   + (CRITIC_STEP if any(record.id == "critic" for record in run.passes) else NO_CRITIC_STEP)
                   + (f"; {repeat_step(run)}" if repeat_step(run) else "")
                   + "; критичность, статусы, количества и вывод вычислены программно."),
              Para("Пояснения, описания последствий и предложения по исправлению — текст модели: по исходному документу "
                   "проверяются только цитаты (место и дословность). Их нужно читать как мнение модели, подтверждённое "
                   "цитатами.", "muted")]
    if run.llm_calls:
        call_rows = []
        for record in run.llm_calls:
            usage = " / ".join("—" if value is None else str(value) for value in
                               (record.prompt_tokens, record.output_tokens, record.thinking_tokens, record.total_tokens))
            flags = (" (повтор после ошибки схемы)" if record.repaired else "") + (" (из записи)" if record.resumed else "") + (
                f" (ошибка: {record.error})" if record.failed else "")
            call_rows.append([record.stage + flags, record.model, record.source,
                              f"{record.attempts} ({record.failed_attempts})", str(record.duration_s), usage])
        blocks.append(Para("Обращения к модели в этом прогоне:", "strong"))
        blocks.append(Table(["Этап", "Модель", "Источник", "Попыток (неудачных)", "Время, с",
                             "Токены: запрос / ответ / рассуждение / всего"], call_rows, [2.0, 1.6, 0.9, 1.0, 0.8, 2.2], small=True))
    sections.append(Section("app-f", "Приложение Е. Методика", blocks))

    commit = (p.git_commit or "без коммита")[:7]
    header = f"ReqSentinel AI · {p.mode} · {p.model} · коммит {commit} · {p.started_at[:10]}"
    return ReportView(title=f"Отчёт о проверке требований: {p.document_title or p.document_name}", document_name=p.document_name,
                      mode=str(p.mode), live=p.mode is RunMode.LIVE, provenance=note, verdict=VERDICT_RU[readiness.verdict],
                      verdict_tone=VERDICT_TONE[readiness.verdict], header_line=header, sections=sections)
