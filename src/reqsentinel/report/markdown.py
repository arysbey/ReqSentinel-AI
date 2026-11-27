"""Russian Markdown report. A pure function of the validated `AnalysisRun` — no model text is added here."""
from __future__ import annotations

import re

from ..models import (
    AnalysisRun,
    Assurance,
    BlockRole,
    Category,
    Finding,
    PassStatus,
    Readiness,
    RunMode,
    SemanticVerdict,
    SourceSpan,
    Status,
)
from ..pipeline.decide import coverage_gaps, decision_queue, duplicate_holder, pass_reach, scope_outcome
from ..pipeline.narrowing import DISPUTED
from ..rubric import ALL, INDIVIDUAL, SET, title
from ..textnorm import shorten

STATUS_MARK = {Status.PASS: "✓", Status.FAIL: "✗", Status.UNCERTAIN: "?", Status.NOT_APPLICABLE: "—"}
STATUS_RU = {Status.PASS: "выполнен", Status.FAIL: "нарушен", Status.UNCERTAIN: "требует уточнения", Status.NOT_APPLICABLE: "неприменим"}
SEVERITY_RU = {"critical": "критичная", "major": "существенная", "minor": "незначительная", "info": "рекомендация"}
CATEGORY_RU = {Category.DEFECT: "дефект", Category.QUESTION: "вопрос владельцу", Category.RECOMMENDATION: "рекомендация"}
VERDICT_RU = {
    Readiness.READY: "ГОТОВ — по документу можно начинать разработку и тестирование",
    Readiness.READY_WITH_CONDITIONS: "ГОТОВ С УСЛОВИЯМИ — начинать можно после устранения перечисленных дефектов и ответов на вопросы",
    Readiness.NOT_READY: "НЕ ГОТОВ — начинать разработку и тестирование по документу нельзя",
    Readiness.INCOMPLETE: "АНАЛИЗ НЕ ЗАВЕРШЁН — вывод о готовности не делается",
}
SEMANTIC_RU = {
    SemanticVerdict.SUPPORTED: "подтверждено", SemanticVerdict.CONTRADICTED_BY_SOURCE: "опровергнуто текстом документа",
    SemanticVerdict.INSUFFICIENT_EVIDENCE: "доказательств недостаточно", SemanticVerdict.REQUIRES_CLARIFICATION: "требует решения владельца",
    SemanticVerdict.DUPLICATE: "дубликат", SemanticVerdict.NOT_CHECKED: "не проверялось",
}
METHOD_RU = {"llm_critic": "независимый критик (LLM)", "rule": "программная проверка", "arithmetic": "арифметическая проверка",
             "not_run": "не выполнялась", "llm_consolidate": "проверка повторов (LLM) и сверка мест программой",
             "hypothesis": "гипотеза, не проверялась"}
SCOPE_APPLICABLE_RU = {"yes": "нужна", "no": "не нужна", "unclear": "неясно"}
SCOPE_STATUS_RU = {"covered": "раскрыта", "gap": "пробел", "not_needed": "не требуется", "not_answered": "без оценки"}
SCOPE_OUTCOME_RU = {
    "not_answered": "**без оценки прохода**",
    "not_needed": "не требуется",
    "not_needed_with_findings": "проход счёл тему ненужной, но к месту есть замечания: {found}",
    "gap_confirmed": "**пробел подтверждён**: {found}",
    "gap_question": "пробел как дефект не подтверждён — открыт вопрос владельцу: {found}",
    "gap_unverified": "**возможный пробел** — замечание без семантической проверки: {found}",
    "gap_recommendation": "пробел как дефект не подтверждён — к месту есть рекомендация: {found}",
    "gap_refuted": "пробел не подтверждён проверкой: {rejected} (причина — в Приложении Г)",
    "gap_unreported": "**пробел** (замечание не составлено)",
    "covered": "раскрыта",
    "covered_with_findings": "раскрыта не полностью: {found}",
    "covered_with_question": "раскрыта, но открыт вопрос владельцу: {found}",
    "covered_with_unverified": "раскрыта по оценке прохода; к месту есть замечание без семантической проверки: {found}",
    "covered_with_recommendation": "раскрыта; к месту есть рекомендация: {found}",
}
SCOPE_KIND_RU = {"confirmed": "подтверждённые дефекты", "question": "вопросы владельцу",
                 "unverified": "без семантической проверки", "recommendation": "рекомендации"}
_OUTCOME_KIND = {"gap_confirmed": "confirmed", "gap_question": "question", "gap_unverified": "unverified",
                 "gap_recommendation": "recommendation", "covered_with_findings": "confirmed",
                 "covered_with_question": "question", "covered_with_unverified": "unverified",
                 "covered_with_recommendation": "recommendation"}


def _grouped(check, skip: str | None = None) -> str:
    kinds = check.finding_kinds
    groups = {kind: [name for name in check.finding_ids if kinds.get(name, "unverified") == kind]
              for kind in SCOPE_KIND_RU if kind != skip}
    return "; ".join(f"{SCOPE_KIND_RU[kind]} — {', '.join(names)}" for kind, names in groups.items() if names)


def scope_result(check) -> str:
    """The final column: computed from published and rejected items, never the pass's first answer alone. The outcome
    names the strongest kind of item about the place; items of the other kinds follow under their own names, so a
    question or an unverified candidate is never listed as a confirmed gap (stage 5Ж)."""
    outcome = check.outcome or scope_outcome(check)
    main = _OUTCOME_KIND.get(outcome)
    if not check.finding_kinds:  # a result written before stage 5Ж: kinds unknown, ids shown as recorded
        found, rest = ", ".join(check.finding_ids) or "—", ""
    elif main:
        found = ", ".join(name for name in check.finding_ids
                          if check.finding_kinds.get(name, "unverified") == main) or "—"
        rest = _grouped(check, skip=main)
    else:
        found, rest = _grouped(check) or "—", ""
    text = SCOPE_OUTCOME_RU[outcome].format(found=found, rejected=", ".join(check.rejected_ids) or "—")
    if rest:
        text += f"; также {rest}"
    if check.status == "not_answered" and check.finding_ids:
        text += f"; замечания к месту: {found}"
    return text


def scope_rows(run: AnalysisRun) -> list[list[str]]:
    """One row per checklist or process place given to the completeness pass: is the topic needed, is it covered."""
    return [[check.location, shorten(check.item, 140), SCOPE_APPLICABLE_RU.get(check.applicable, check.applicable),
             SCOPE_STATUS_RU.get(check.status, check.status), shorten(check.note, 220) or "—", scope_result(check)]
            for check in run.scope_checks]


SCOPE_HEADER = ["Место", "Пункт или процесс", "Тема для объёма", "Первичная оценка прохода", "Обоснование прохода",
                "Итог после проверки"]
APPENDIX_D_TITLE = "Приложение Г. Отклонённые кандидаты и объединённые повторы"


def appendix_d_intro(run: AnalysisRun) -> str:
    summary = run.summary
    return (f"Кандидатов всего: {summary.candidates_total}. Опубликовано: {len(run.findings)}. Отклонено проверкой: "
            f"{summary.candidates_rejected} (Г.1). Объединено как повторы: {summary.candidates_merged} (Г.2) — это не "
            "отказ: та же проблема показана один раз в итоговом замечании, цитаты перенесены туда. Отклонённые кандидаты "
            "не считаются дефектами и приведены для прозрачности: цитата не найдена в исходнике, текст документа "
            "опровергает утверждение или доказательств недостаточно."
            + (f" Кроме того, в Г.1 перечислены гипотезы проверок: {summary.hypotheses_total} — новые утверждения, "
               "которые проверка написала, сокращая замечание; они не кандидаты, не опубликованы и не проверялись."
               if summary.hypotheses_total else ""))


def rejected_rows(run: AnalysisRun, source=None) -> list[list[str]]:
    source = source or _source
    return [[finding.id, finding.title, source(finding), ", ".join(finding.requirement_ids) or "—",
             " ".join(finding.verification_notes) or "—"] for finding in run.rejected_findings if not finding.duplicate]


def merged_rows(run: AnalysisRun, source=None) -> list[list[str]]:
    source = source or _source
    rows = []
    published = {id(item) for item in run.findings}
    for finding in run.rejected_findings:
        if not finding.duplicate:
            continue
        holder = duplicate_holder(run, finding)
        where = "—" if holder is None else (f"{holder.id} (опубликовано)" if id(holder) in published
                                            else f"{holder.id} (отклонено, см. Г.1)")
        rows.append([finding.id, finding.title, source(finding), where, " ".join(finding.verification_notes) or "—"])
    return rows
def queue_text(finding: Finding) -> str:
    """Heading of a queue entry that has no owner question of its own."""
    if finding.category is Category.DEFECT:
        return f"Исправить: {finding.title}"
    return f"Подтвердите или опровергните: {finding.title}"


# A pass that ran but left required units unconfirmed (pairs, dimensions, aspects, criteria) is not "done".
PARTIAL_STATUS_RU = "выполнен частично"
PASS_STATUS_RU = {PassStatus.DONE: "выполнен", PassStatus.NOT_APPLICABLE: "неприменим", PassStatus.FAILED: "**не выполнен**",
                  PassStatus.SKIPPED: "**пропущен**"}
TYPE_RU = {
    "ambiguity": "двусмысленность", "unverifiable": "непроверяемость", "incomplete": "неполная формулировка",
    "contradiction": "противоречие", "inconsistency": "несогласованность", "omission": "пропуск",
    "not_singular": "несколько требований в одном", "design_constraint": "лишнее проектное решение",
    "infeasible": "неосуществимость", "incorrect": "некорректность", "unnecessary": "избыточное требование",
    "traceability_gap": "разрыв прослеживаемости", "terminology": "терминология", "redundancy": "дублирование",
    "nonconforming": "нарушение оформления или соглашения", "other": "прочее",
}
KIND_RU = {
    "business_goal": "бизнес-цель", "functional": "функциональное", "non_functional": "нефункциональное", "data": "данные",
    "integration": "интеграция", "interface": "интерфейс (API)", "ui": "интерфейс пользователя", "constraint": "ограничение",
    "acceptance_criterion": "критерий приёмки",
}
ROLE_RU = {
    BlockRole.REQUIREMENT: "требования", BlockRole.CONTEXT: "контекст и пояснения", BlockRole.EXAMPLE: "примеры",
    BlockRole.TEMPLATE: "незаполненные поля шаблона", BlockRole.METADATA: "реквизиты документа",
    BlockRole.STRUCTURE: "заголовки и шапки таблиц", BlockRole.UNCLASSIFIED: "не классифицировано",
}
ASSURANCE_RU = {
    Assurance.ESTABLISHED_BY_RULE: "доказано программно (детерминированное правило)",
    Assurance.CRITIC_SUPPORTED: "подтверждено независимым критиком (LLM)",
    Assurance.UNVERIFIED: "не проверено семантически — кандидат, не подтверждённый дефект; нужен просмотр человеком",
    Assurance.REJECTED: "отклонено",
}
ASSURANCE_SHORT_RU = {Assurance.ESTABLISHED_BY_RULE: "доказано кодом", Assurance.CRITIC_SUPPORTED: "подтверждено критиком",
                      Assurance.UNVERIFIED: "не проверено", Assurance.REJECTED: "отклонено"}
# stage 5И: checked by the critic, but a refuted or unproven part could not be separated — not a confirmed defect
PARTIAL_RU = ("подтверждено критиком лишь частично: оспоренную часть не удалось отделить от формулировки — кандидат, а не "
              "подтверждённый дефект; нужен просмотр человеком")
PARTIAL_SHORT_RU = "подтверждено частично"


def assurance_ru(finding: Finding, short: bool = False) -> str:
    if finding.assurance is Assurance.UNVERIFIED and finding.unconfirmed_parts:
        return PARTIAL_SHORT_RU if short else PARTIAL_RU
    return (ASSURANCE_SHORT_RU if short else ASSURANCE_RU)[finding.assurance]


def semantic_ru(finding: Finding) -> str:
    """The semantic verdict as shown; a SUPPORTED verdict with an inseparable unsupported part reads «частично»."""
    check = finding.semantic
    if check is not None and check.verdict is SemanticVerdict.SUPPORTED and finding.unconfirmed_parts:
        return "подтверждено частично (оспоренная часть не отделена)"
    return SEMANTIC_RU[check.verdict] if check is not None else ""


def unchecked_lines(run: AnalysisRun) -> list[str]:
    """The appendix lines on published items that are not confirmed: without a semantic verdict, and (stage 5И)
    checked but supported only in part."""
    unverified = [finding for finding in run.findings if finding.assurance is Assurance.UNVERIFIED]
    not_checked = [finding.id for finding in unverified if not finding.unconfirmed_parts]
    partial = [finding.id for finding in unverified if finding.unconfirmed_parts]
    lines = [f"Опубликованных замечаний без семантической проверки: {len(not_checked)}"
             + (f" ({', '.join(not_checked)})." if not_checked else ".")]
    if partial:
        lines.append(f"Замечаний, подтверждённых критиком лишь частично (не подтверждённые дефекты): {len(partial)} "
                     f"({', '.join(partial)}).")
    return lines
VERIFICATION_RU = {"verified": "все цитаты найдены в исходном тексте",
                   "partially_verified": "найдена часть цитат; опубликованы только найденные",
                   "rejected": "цитаты не подтверждены"}
CRITIC_STEP = ("кандидаты прошли семантическую проверку независимым критиком и программной арифметикой; опровергнуть "
               "кандидата критик может только текстом документа, иначе кандидат становится вопросом владельцу")
NO_CRITIC_STEP = ("семантической проверки в версии агента, сделавшей этот прогон, не было: все опубликованные замечания — "
                  "кандидаты с найденными цитатами, а не подтверждённые дефекты")
def repeat_step(run: AnalysisRun) -> str:
    """The repeat-check step of the method as it actually went in this run ("" for a run made before it existed)."""
    record = next((record for record in run.passes if record.id == "consolidate"), None)
    if record is None:
        return ""
    if record.status is PassStatus.DONE:
        return ("принятые замечания отдельным запросом сверены на повторы: одна проблема, найденная в разных местах, "
                "показана один раз со всеми цитатами, а замечания о разных требованиях программа не объединяет")
    if record.status is PassStatus.NOT_APPLICABLE:
        return "сверка принятых замечаний на повторы не потребовалась: принятых замечаний меньше двух"
    return "сверка принятых замечаний на повторы не выполнена (см. Приложение Д): повторы могли остаться"


def limitations(run: AnalysisRun) -> str:
    """Limitations paragraph; it names the semantic check only if this run actually had one."""
    critic = ("Семантическая проверка выполняется той же моделью в другой роли, поэтому её ошибки могут совпадать с "
              "ошибками основного прохода." if any(record.id == "critic" for record in run.passes)
              else "Семантической проверки в этом прогоне не было: опубликованные замечания — кандидаты.")
    return ("Проверка статическая и автоматическая: оценивается текст документа, а не предметная область за его пределами. "
            f"{critic} Результаты модели могут различаться между прогонами.")


KEY_TYPES = (
    ("Непроверяемые формулировки", {"unverifiable"}),
    ("Противоречивые формулировки", {"contradiction", "inconsistency"}),
    ("Неполные формулировки и пропуски", {"incomplete", "omission", "traceability_gap"}),
)


_LINK_SYNTAX = re.compile(r"!\[|\]\(")


def _text(value: str | None) -> str:
    """Model- or document-derived text on one line, unable to open HTML, a link/image or a new Markdown block.

    Link and image syntax is neutralised by escaping only («![» → «!\\[», «](» → «]\\(»): the printed characters stay the
    same, so a reader or a checker that drops backslash escapes sees the source quotation unchanged.
    """
    flat = " ".join((value or "").split()).replace("<", "&lt;")
    return _LINK_SYNTAX.sub(lambda match: "!\\[" if match.group(0) == "![" else "]\\(", flat)


def _code(value: str | None) -> str:
    """Inline code for a name taken from the input: a backtick in it would end the code span early."""
    return "`" + " ".join((value or "").split()).replace("`", "'") + "`"


def _cell(text: str | None) -> str:
    return _text(text).replace("|", "\\|") or "—"


def _quote(span: SourceSpan, limit: int = 400) -> str:
    return f"«{_text(shorten(span.quote, limit))}» — {span.location}"


def _req_label(run: AnalysisRun, requirement_id: str) -> str:
    for requirement in run.requirements:
        if requirement.id == requirement_id:
            return f"{requirement.id} ({_text(requirement.original_id)})" if requirement.original_id else requirement.id
    return requirement_id


def _finding_ref(finding: Finding) -> str:
    label = SEVERITY_RU[finding.severity.value] if finding.category is Category.DEFECT else (
        f"вопрос, приоритет: {SEVERITY_RU[finding.severity.value]}" if finding.category is Category.QUESTION else "рекомендация")
    if finding.assurance is Assurance.UNVERIFIED:
        label += f", {assurance_ru(finding, short=True)}"
    return f"**{finding.id}** [{label}] {_text(finding.title)}"


def defect_count_line(summary) -> str:
    """One wording for the published-defect counts, shared by every report format."""
    severity = summary.findings_by_severity
    confirmed = summary.defects_established + summary.defects_critic_supported
    return (f"Дефектов с подтверждёнными цитатами: {summary.findings_total}, из них подтверждено {confirmed} "
            f"(программно {summary.defects_established}, критиком {summary.defects_critic_supported}) и не проверено "
            f"семантически {summary.defects_unverified}; по критичности: критичных {severity.get('critical', 0)}, "
            f"существенных {severity.get('major', 0)}, незначительных {severity.get('minor', 0)}.")


SOURCE_RU = {"review_each": "проверка требования", "set_acceptance": "проход «критерии приёмки»", "set_logic": "проход «согласованность»",
             "set_interface": "проход «интерфейс»", "set_review": "проход «полнота набора»", "whole_document": "целостное чтение документа"}


def _source(finding: Finding) -> str:
    if finding.rule_id:
        return f"правило `{finding.rule_id}`"
    return SOURCE_RU.get(finding.found_by or "", "модель")


def merged_text(finding: Finding) -> str | None:
    """Candidates folded into this finding: same problem found by other passes; their quotations are listed above."""
    if not finding.merged:
        return None
    return "; ".join(f"«{item.title}» ({SOURCE_RU.get(item.found_by or '', item.found_by or 'модель')}, "
                     f"{TYPE_RU.get(item.type.value, item.type.value)})" for item in finding.merged)


def token_limit_text(usage) -> str:
    """Hard attempt cap and soft token cap, worded the same in every report format."""
    attempts = f"попыток не более {usage.max_requests} (жёсткий лимит)" if usage.max_requests else "попыток без лимита"
    if usage.max_total_tokens:
        allowance = f" и резерв на ответ {usage.output_allowance}" if usage.output_allowance else ""
        tokens = (f"токенов ≈{usage.max_total_tokens} (мягкий лимит: перед каждой попыткой резервируются оценка запроса"
                  f"{allowance}; фактический расход может отличаться)")
    else:
        tokens = "токенов без лимита"
    text = f"{attempts}; {tokens}"
    if usage.token_overrun:
        text += f"; **фактический расход превысил лимит токенов на {usage.token_overrun}**"
    if usage.budget_exhausted:
        text += "; **лимит исчерпан**"
    return text


def cost_text(cost) -> str:
    text = (f"${cost.charged_usd:.4f}: наблюдаемая ${cost.observed_usd:.4f} + верхняя граница по попыткам с неизвестным "
            f"исходом ${cost.unknown_outcome_upper_usd:.4f}; лимит прогона ${cost.run_limit_usd:.2f}, общий бюджет "
            f"${cost.budget_usd:.2f}, до прогона учтено ${cost.spent_before_usd:.4f}; наибольший резерв попытки "
            f"${cost.max_reservation_usd:.4f}")
    if cost.refused_reservations:
        text += f"; не отправлено из-за лимита: {cost.refused_reservations}"
    if cost.ledger_problem:
        text += f"; журнал расходов: {cost.ledger_problem}"
    return text + f"; цены: {cost.pricing_source}, сверены {cost.pricing_verified}"


def generation_text(passport) -> str | None:
    """Settings that change what the model does or costs; absent in results written before 4B."""
    settings = passport.generation
    if not settings:
        return None
    names = {"effort": "глубина размышлений (effort)", "thinking_level": "уровень размышлений", "max_output_tokens":
             "лимит ответа, токенов", "prompt_cache": "кэш промпта", "api_version": "версия API"}
    return "; ".join(f"{names.get(key, key)}: {'по умолчанию модели' if value is None else value}"
                     for key, value in settings.items())


def _usage_rows(run: AnalysisRun) -> list[tuple[str, str]]:
    usage = run.passport.usage
    if usage is None:
        return [("Обращений к модели", str(run.summary.llm_requests))]
    rows = []
    if run.passport.mode is RunMode.LIVE:
        if run.passport.provider_id == "anthropic":  # thinking is billed as output and is not reported separately
            tokens = (f"запрос {usage.fresh_prompt_tokens} (из кэша {usage.fresh_cached_tokens}, записано в кэш "
                      f"{usage.fresh_cache_write_tokens}), ответ {usage.fresh_output_tokens} (включая размышления модели), "
                      f"всего {usage.fresh_total_tokens}")
        else:
            tokens = (f"запрос {usage.fresh_prompt_tokens}, ответ {usage.fresh_output_tokens}, рассуждение {usage.fresh_thinking_tokens}, "
                      f"всего {usage.fresh_total_tokens}" + (f", из кэша сервиса {usage.fresh_cached_tokens}" if usage.fresh_cached_tokens else ""))
        if not usage.fresh_usage_complete:
            tokens += f"; для части ответов сервис не сообщил расход (оценка по длине: ≈{usage.estimated_tokens_without_usage})"
        rows += [("Новые обращения к API", f"попыток {usage.fresh_attempts}, из них неудачных {usage.fresh_failed_attempts}; "
                                           f"успешных ответов {usage.fresh_successful_calls}"),
                 ("Токены новых обращений (по данным сервиса)", tokens)]
        if usage.cost is not None:
            rows.append(("Стоимость (оценка по токенам, не счёт провайдера)", cost_text(usage.cost)))
    if usage.mock_calls:
        rows.append(("Ответы заглушки (MOCK)", str(usage.mock_calls)))
    if usage.replayed_calls:
        rows.append(("Ответы из записи (REPLAY)", f"{usage.replayed_calls}, токенов в записи: {usage.replayed_total_tokens}"))
    if usage.resumed_calls:
        rows.append(("Ответов взято из записи прерванного живого прогона (--resume)",
                     f"{usage.resumed_calls}, токенов в записи: {usage.resumed_total_tokens}; новых запросов по ним не было"))
    rows.append(("Лимиты прогона", token_limit_text(usage)))
    if usage.cancelled:
        rows.append(("Остановка", f"анализ остановлен пользователем: {usage.cancelled}"))
    rows.append(("Переключения на резервную модель", "; ".join(usage.fallback_events) or "не было"))
    return rows


def _passport(run: AnalysisRun) -> list[str]:
    p = run.passport
    document = run.document
    volume = f"{document.line_count} строк" if document.line_count else f"{document.pages} стр."
    version = f"{p.agent_version}"
    if p.git_commit:
        version += f", коммит `{p.git_commit}`" + (" + незакоммиченные изменения" if p.git_dirty else "")
    else:
        version += " (запуск вне Git-репозитория, коммит недоступен)"
    actual = ", ".join(f"`{name}`" for name in p.model_versions) or "—"
    rows = [
        ("Документ", _code(p.document_name) + (f" — «{_text(p.document_title)}»" if p.document_title else "")),
        ("SHA-256 входного файла", f"`{p.document_sha256}`"),
        ("Формат и объём", f"{p.document_format}, {volume}, {document.size_bytes} байт, блоков текста: {len(document.blocks)}"),
        ("Дата и время прогона", f"{p.started_at} — {p.finished_at or '—'} ({p.duration_s} с)"),
        ("Модель", f"{p.provider}, основная `{p.model}`; фактически отвечали: {actual}"),
        *([("Параметры генерации", generation_text(p))] if generation_text(p) else []),
        ("Режим", f"**{p.mode}**"),
        ("Агент", f"{p.agent_name}, версия {version}"),
        *([("Отпечаток движка анализа", f"`{p.engine_fingerprint}`")] if p.engine_fingerprint else []),
        ("Версия рубрики критериев", p.rubric_version),
        ("Идентификатор прогона", f"`{p.run_id}`"),
        ("Статус завершения", f"**{completion_text(run)}**" if p.status != "COMPLETED" else completion_text(run)),
        *_usage_rows(run),
    ]
    lines = ["| Параметр | Значение |", "| :--- | :--- |"] + [f"| {name} | {_cell(value)} |" for name, value in rows]
    if p.mode is not RunMode.LIVE:
        lines = [f"> **Внимание.** Отчёт сформирован в режиме {p.mode}: это не результат живого обращения к LLM "
                 "и он не может сдаваться как итоговый отчёт агента.", "", *lines]
    for warning in document.warnings:
        lines += ["", f"> Предупреждение при чтении документа: {_text(warning)}"]
    return lines


def completion_text(run: AnalysisRun) -> str:
    """Run completion and coverage are different things: every stage may have run while part of the text or of a set
    pass stayed unconfirmed. The passport says both, so "completed" never reads as "everything was checked"."""
    if run.passport.status != "COMPLETED":
        if run.passport.execution_status == "COMPLETED":  # stage 5Ж: requests done, coverage below a threshold
            return "все запросы к модели выполнены, но покрытие анализа ниже порога (причины — в разделе «Итог»)"
        return "прогон завершён не полностью"
    if run.readiness is not None and run.readiness.verdict is Readiness.INCOMPLETE:
        return ("все этапы выполнены; вывод о готовности не сделан — он зависит от непроверенных замечаний "
                "(раздел «Итог»)")
    gaps = len(coverage_gaps(run))
    if gaps:
        return f"все этапы выполнены; покрытие проверки неполное (пробелов: {gaps}, перечислены в разделе «Итог»)"
    return "прогон завершён полностью"


UNCONFIRMED_LABEL = "Не подтверждено, выводом отчёта не является"


def unconfirmed_text(finding: Finding) -> str:
    named = [part for part in finding.unconfirmed_parts if part != DISPUTED]
    if not named:  # stage 5И: the critic disputed a part without naming it verbatim
        return ("критик счёл часть утверждения опровергнутой или не доказанной, но дословно её не назвал; поэтому "
                "подтверждённым не считается всё утверждение (что оспорено — в строке семантической проверки)")
    parts = "; ".join(f"«{part}»" for part in named)
    return (f"{parts} — критик счёл эту часть опровергнутой или не доказанной, а отделить её от остального "
            "утверждения без изменения смысла программа не смогла")


def _semantic_line(finding: Finding) -> list[str]:
    if finding.semantic is None:
        return []
    check = finding.semantic
    lines = [f"- **Семантическая проверка:** {semantic_ru(finding)} ({METHOD_RU.get(check.method, check.method)})"
             + (f". {_text(check.reasoning)}" if check.reasoning else "")]
    lines += [f"  - Учтённый текст документа: {_quote(item.span, 200)}" for item in check.counter_evidence if item.span]
    return lines


def _finding_card(run: AnalysisRun, finding: Finding) -> list[str]:
    requirements = ", ".join(_req_label(run, req_id) for req_id in finding.requirement_ids) or "набор в целом"
    severity = SEVERITY_RU[finding.severity.value] if finding.category is not Category.QUESTION else (
        f"приоритет вопроса — {SEVERITY_RU[finding.severity.value]}")
    lines = [
        f"### {finding.id}. {_text(finding.title)}", "",
        f"- **Категория:** {CATEGORY_RU[finding.category]} · **Критичность:** {severity}",
        f"- **Доказанность:** {assurance_ru(finding)}",
        f"- **Критерий:** {title(finding.criterion)} · **Тип:** {TYPE_RU.get(finding.type.value, finding.type.value)}"
        f" · **Уровень:** {'набор требований' if finding.scope.value == 'set' else 'отдельное требование'} · **Источник:** {_source(finding)}",
        f"- **Требования:** {requirements}",
        "- **Доказательства из документа:**",
    ]
    lines += [f"  - {_quote(span)}" for span in finding.primary_spans]
    record = finding.materiality
    if record is not None and record.established:  # stage 5Н: why the item is material, as the critic showed and code checked
        lines.append(f"- **Существенность:** обязательство — {_text(record.obligation)}; последствие — {_text(record.consequence)}")
        lines += [f"  - зависит от решения: {_quote(item.span)}" for item in record.depends_on if item.span]
        lines += [f"  - прочтение: {_text(reading)}" for reading in record.interpretations]
    if finding.inherited_spans:  # stage 5М: provenance of merged duplicates, shown apart from the proof of this claim
        lines.append("- **Места объединённых повторов** (перенесены для истории; утверждение этого замечания они не доказывают): "
                     + "; ".join(dict.fromkeys(span.location for span in finding.inherited_spans)))
    if merged_text(finding):
        lines.append(f"- **Та же проблема найдена также как:** {_text(merged_text(finding))} — объединено, цитаты перенесены")
    lines.append(f"- **В чём суть:** {_text(finding.explanation)}")
    if finding.unconfirmed_parts:
        lines.append(f"- **{UNCONFIRMED_LABEL}:** {_text(unconfirmed_text(finding))}")
    if finding.inspected_scope:
        lines.append(f"- **Где искали недостающее:** {_text(finding.inspected_scope)}")
    if finding.impact:
        lines.append(f"- **Чем грозит:** {_text(finding.impact)}")
    if finding.suggestion:
        lines.append(f"- **Предложение по исправлению (вариант агента):** {_text(finding.suggestion)}")
    if finding.severity_basis:
        lines.append(f"- **Почему такая критичность:** {_text(finding.severity_basis)}")
    lines += _semantic_line(finding)
    confidence = f"; уверенность, указанная моделью, {finding.confidence:.2f} (не вероятность)" if finding.confidence is not None else ""
    lines.append(f"- **Проверка цитат:** {VERIFICATION_RU[finding.verification.value]}{confidence}")
    lines += [f"  - {_text(note)}" for note in finding.verification_notes]
    return lines + [""]


def _passes_table(run: AnalysisRun) -> list[str]:
    if not run.passes:
        return ["Охват проходов не записан: прогон сделан версией агента, которая ещё не вела учёт проходов."]
    lines = ["| Проход | Метод | Статус | Охват | Кандидатов | Примечание |", "| :--- | :--- | :--- | :--- | :---: | :--- |"]
    for record in run.passes:
        reach = pass_reach(record)
        note = " ".join(filter(None, [record.reason, *record.notes]))
        status = PARTIAL_STATUS_RU if record.status is PassStatus.DONE and record.unconfirmed else PASS_STATUS_RU[record.status]
        lines.append(f"| {_cell(record.title)} | {record.method} | {status} | {_cell(reach)} | "
                     f"{record.candidates} | {_cell(note)} |")
    return lines


def render_markdown(run: AnalysisRun, note: str | None = None) -> str:
    """`note` states the provenance of a re-rendered saved result (historical run, no new analysis)."""
    summary = run.summary
    readiness = run.readiness
    by_id = {finding.id: finding for finding in run.findings}
    found = [finding for finding in run.findings if finding.category is Category.DEFECT]
    advice = [finding for finding in run.findings if finding.category is Category.RECOMMENDATION]
    out: list[str] = [f"# Отчёт о проверке требований: {_text(run.passport.document_title or run.passport.document_name)}", ""]
    if note:
        out += [f"> **Происхождение отчёта.** {_text(note)}", ""]
    out += ["Отчёт сформирован автоматически агентом ReqSentinel AI. Каждое замечание ссылается на место в документе цитатой, "
            "вырезанной из исходного текста. Цитата доказывает, где находится спорный текст; что текст действительно означает "
            "дефект, отдельно проверяют независимый критик и программные правила (раздел 5, Приложение Д). Дефекты, вопросы "
            "владельцу и рекомендации разделены. Количества, критичность и вывод о готовности вычислены программно.", ""]

    out += ["## 1. Паспорт прогона", "", *_passport(run), ""]

    out += ["## 2. Краткий вывод", "", f"**{VERDICT_RU[readiness.verdict]}.**", ""]
    out += [f"- {_text(reason)}" for reason in readiness.reasons]
    severity = summary.findings_by_severity
    out += ["", f"Требований выделено: **{summary.requirements_total}**. {defect_count_line(summary)} "
            f"Вопросов владельцу: **{summary.questions_total}**. Рекомендаций: {summary.recommendations_total}. "
            f"Отклонённых кандидатов: {summary.candidates_rejected}; объединено повторов: {summary.candidates_merged}.", ""]

    # ------------------------------------------------------------------ extraction
    out += ["## 3. Как агент нарезал требования", "",
            "Идентификатор в отчёте присваивает агент по порядку в документе. Идентификатор в документе указан, только если "
            "он есть в исходном тексте; для остальных требований сохранена цитата.", "",
            "| ID в отчёте | ID в документе | Тип | Краткая формулировка | Место | Цитата из документа |",
            "| :--- | :--- | :--- | :--- | :--- | :--- |"]
    for requirement in run.requirements:
        places = "; ".join(dict.fromkeys(span.location for span in requirement.spans))
        quote = " ⏎ ".join(shorten(span.quote, 140) for span in requirement.spans[:3])
        if len(requirement.spans) > 3:
            quote += f" ⏎ … (+{len(requirement.spans) - 3} блок.)"
        out.append(f"| {requirement.id} | {_cell(requirement.original_id)} | {KIND_RU.get(requirement.kind.value, requirement.kind.value)} "
                   f"| {_cell(requirement.statement)} | {_cell(places)} | {_cell(quote)} |")
    roles: dict[BlockRole, int] = {}
    for role in run.block_roles.values():
        roles[role] = roles.get(role, 0) + 1
    coverage = ", ".join(f"{ROLE_RU[role]} — {count}" for role, count in sorted(roles.items(), key=lambda item: -item[1]))
    coverage = f"из них {coverage}" if coverage else "роли блоков не определены, потому что требования не выделены"
    out += ["", f"Покрытие текста: всего блоков {summary.blocks_total}; {coverage}.", ""]
    unclassified = [block for block in run.document.blocks if run.block_roles.get(block.id) is BlockRole.UNCLASSIFIED]
    if unclassified:
        listed = "; ".join(f"{block.location()}: «{_text(shorten(block.text, 60))}»" for block in unclassified[:15])
        out += [f"Блоки, которые модель не отнесла ни к требованиям, ни к вспомогательному тексту ({len(unclassified)}): {listed}.", ""]
    if run.uncovered_normative:
        listed = "; ".join(f"{span.location}: «{_text(shorten(span.quote, 90))}»" for span in run.uncovered_normative[:12])
        out += [f"Текст с формулировкой обязательства, который не вошёл ни в одно требование ({len(run.uncovered_normative)}; "
                f"найден программно, проверьте вручную): {listed}.", ""]

    # ------------------------------------------------------------------ per requirement
    out += ["## 4. Проверка каждого требования", "",
            "Обозначения: ✓ — критерий выполнен; ✗ — дефект подтверждён; ? — нужен ответ владельца, или модель отметила "
            "проблему без подтверждённого доказательства; — — критерий неприменим.", "",
            "| Требование | " + " | ".join(criterion.short for criterion in INDIVIDUAL) + " | Замечания |",
            "| :--- | " + " | ".join(":---:" for _ in INDIVIDUAL) + " | :--- |"]
    reviews = {review.requirement_id: review for review in run.reviews}
    for requirement in run.requirements:
        review = reviews.get(requirement.id)
        marks = [STATUS_MARK[assessment.status] for assessment in review.assessments] if review else ["?"] * len(INDIVIDUAL)
        ids = sorted({finding_id for assessment in (review.assessments if review else []) for finding_id in assessment.finding_ids})
        out.append(f"| {_cell(_req_label(run, requirement.id))} | " + " | ".join(marks) + f" | {', '.join(ids) or '—'} |")
    out.append("")
    for requirement in run.requirements:
        review = reviews.get(requirement.id)
        out += [f"### {_req_label(run, requirement.id)}. {_text(shorten(requirement.statement, 110))}", ""]
        out += [f"> {_quote(span)}" for span in requirement.spans]
        out.append("")
        if review is None or not review.reviewed:
            out += ["Проверка не выполнена: модель не вернула оценку по этому требованию.", ""]
            continue
        problems = [assessment for assessment in review.assessments if assessment.status in (Status.FAIL, Status.UNCERTAIN)
                    or assessment.finding_ids]
        if not problems:
            out += ["Нарушений по критериям не выявлено.", ""]
            continue
        for assessment in problems:
            if assessment.finding_ids:
                for finding_id in assessment.finding_ids:
                    finding = by_id[finding_id]
                    places = "; ".join(_quote(span, 160) for span in finding.primary_spans)
                    out.append(f"- **{title(assessment.criterion)} — {STATUS_RU[assessment.status]}.** {_finding_ref(finding)}. {places}")
            else:
                out.append(f"- **{title(assessment.criterion)} — {STATUS_RU[assessment.status]}.** {_text(assessment.note)}")
        out.append("")

    # ------------------------------------------------------------------ set
    out += ["## 5. Проверка всего набора требований", "",
            "Набор проверяется несколькими целевыми проходами; программа заранее подбирает пары требований и факты (числа, "
            "сроки, статусы, поля интерфейса), которые нужно сопоставить. Охват каждого прохода записан — пропущенный проход "
            "виден в таблице и делает анализ незавершённым.", "", *_passes_table(run), "",
            "| Критерий набора | Результат | Комментарий | Замечания |", "| :--- | :--- | :--- | :--- |"]
    for assessment in run.set_assessments:
        out.append(f"| {title(assessment.criterion)} | {STATUS_MARK[assessment.status]} {STATUS_RU[assessment.status]} "
                   f"| {_cell(assessment.note)} | {', '.join(assessment.finding_ids) or '—'} |")
    out.append("")
    set_items = [finding for finding in run.findings if finding.scope.value == "set"]
    if set_items:
        out += ["Замечания, видимые только при сопоставлении разных мест документа:", ""]
        for finding in set_items:
            places = "; ".join(_quote(span, 160) for span in finding.primary_spans)
            out.append(f"- {_finding_ref(finding)} ({TYPE_RU.get(finding.type.value, finding.type.value)}; {_source(finding)}). {places}")
        out.append("")
    elif run.set_assessments:
        out += ["Нарушений на уровне набора не подтверждено.", ""]

    # ------------------------------------------------------------------ summary
    out += ["## 6. Сводка", "", "| Показатель | Значение |", "| :--- | :--- |",
            f"| Требований выделено | {summary.requirements_total} |",
            f"| Требований с опубликованными дефектами | {summary.requirements_with_violations} |",
            f"| Дефектов с подтверждёнными цитатами | {summary.findings_total} |",
            f"| — доказано программно / подтверждено критиком | {summary.defects_established} / {summary.defects_critic_supported} |",
            f"| — не проверено семантически (кандидаты) | {summary.defects_unverified} |",
            f"| — на уровне отдельных требований | {summary.findings_requirement_scope} |",
            f"| — на уровне набора | {summary.findings_set_scope} |",
            f"| Критичных / существенных / незначительных | {severity.get('critical', 0)} / {severity.get('major', 0)} / "
            f"{severity.get('minor', 0)} |",
            f"| Вопросов владельцу / рекомендаций | {summary.questions_total} / {summary.recommendations_total} |",
            f"| Кандидатов всего / отклонено проверкой / объединено как повторы | {summary.candidates_total} / "
            f"{summary.candidates_rejected} / {summary.candidates_merged} |",
            f"| Цитат проверено / подтверждено исходным текстом | {summary.evidence_total} / {summary.evidence_verified} |", ""]
    out += ["| Ключевой тип дефекта | Количество | Замечания |", "| :--- | :---: | :--- |"]
    for label, types in KEY_TYPES:
        ids = [finding.id for finding in found if finding.type.value in types]
        out.append(f"| {label} | {len(ids)} | {', '.join(ids) or '—'} |")
    out.append("")
    if summary.findings_by_type:
        types = ", ".join(f"{TYPE_RU.get(name, name)} — {count}" for name, count in sorted(summary.findings_by_type.items(), key=lambda item: -item[1]))
        out += [f"Все дефекты по типам: {types}.", ""]
    out += ["**Критичные дефекты:**", ""]
    critical = [by_id[finding_id] for finding_id in summary.critical_finding_ids]
    if critical:
        for finding in critical:
            places = "; ".join(dict.fromkeys(span.location for span in finding.primary_spans))
            out.append(f"- {_finding_ref(finding)} — {TYPE_RU.get(finding.type.value, finding.type.value)}; {places}.")
    else:
        out.append("- Критичных дефектов не подтверждено.")
    out.append("")

    # ------------------------------------------------------------------ verdict
    out += ["## 7. Итог", "", f"**{VERDICT_RU[readiness.verdict]}.**", ""]
    out += [f"- {_text(reason)}" for reason in readiness.reasons]
    out.append("")
    if readiness.fix_first:
        out += ["**Что исправить в первую очередь:**", ""]
        for position, finding_id in enumerate(readiness.fix_first, start=1):
            finding = by_id[finding_id]
            places = "; ".join(dict.fromkeys(span.location for span in finding.primary_spans))
            action = f" {_text(finding.suggestion)}" if finding.suggestion else ""
            out.append(f"{position}. {_finding_ref(finding)} ({places}).{action}")
        out.append("")

    # ------------------------------------------------------------------ appendices
    out += ["## Приложение А. Дефекты с подтверждёнными цитатами", "",
            "У каждого дефекта указана доказанность: «доказано программно», «подтверждено независимым критиком» или "
            "«не проверено семантически». Непроверенный дефект — кандидат, а не подтверждённый дефект.", ""]
    if found:
        for finding in found:
            out += _finding_card(run, finding)
    else:
        out += ["Подтверждённых нарушений нет.", ""]

    queue = decision_queue(run.findings)
    out += ["## Приложение Б. Очередь решений для владельца требований", "",
            "Всё, что должен сделать владелец документа или аналитик: решить вопрос или исправить дефект, — по убыванию "
            "важности (серьёзность, затем охват последствий). Варианты — предложения агента, а не принятые решения. Вопрос, "
            "повторяющий уже заданный о том же месте, указан при нём, а не отдельно.", ""]
    if queue:
        for number, (finding, related) in enumerate(queue, start=1):
            question = finding.owner_question
            text = question.question if question else queue_text(finding)
            also = f"; тот же вопрос возникает в {', '.join(item.id for item in related)}" if related else ""
            out += [f"**{number}. {_text(text)}** (к {finding.id}, {CATEGORY_RU[finding.category]}, "
                    f"важность — {SEVERITY_RU[finding.severity.value]}{also})", ""]
            if finding.category is Category.QUESTION or not question:
                out.append(f"- Суть: {_text(finding.explanation)}")
            if not question and finding.suggestion:
                out.append(f"- Предложение агента: {_text(finding.suggestion)}")
            if question and question.why_it_matters:
                out.append(f"- Почему важно: {_text(question.why_it_matters)}")
            out += [f"- Место в документе: {_quote(span, 160)}" for span in finding.primary_spans]
            if question:
                out += [f"- Вариант {index}: {_text(option)}" for index, option in enumerate(question.options, start=1)]
                if question.acceptance_scenario:
                    out.append(f"- Сценарий приёмки для закрепления решения: {_text(question.acceptance_scenario)}")
            if finding.category is Category.QUESTION and finding.semantic and finding.semantic.reasoning:
                out.append(f"- Почему это вопрос, а не дефект: {_text(finding.semantic.reasoning)}")
            out.append("")
    else:
        out += ["Вопросов нет.", ""]

    out += ["## Приложение В. Рекомендации (необязательные улучшения)", ""]
    if advice:
        for finding in advice:
            places = "; ".join(_quote(span, 160) for span in finding.primary_spans)
            out += [f"- {_finding_ref(finding)}. {_text(finding.explanation)} {places}"
                    + (f" Предложение: {_text(finding.suggestion)}" if finding.suggestion else "")]
        out.append("")
    else:
        out += ["Рекомендаций нет.", ""]

    out += [f"## {APPENDIX_D_TITLE}", "", appendix_d_intro(run), "", "### Г.1. Отклонённые проверкой", ""]
    rows = rejected_rows(run)
    if rows:
        out += ["| № | Кандидат | Источник | Требования | Причина отклонения |", "| :--- | :--- | :--- | :--- | :--- |"]
        out += ["| " + " | ".join(_cell(value) for value in row) + " |" for row in rows]
    else:
        out.append("Отклонённых кандидатов нет.")
    out += ["", "### Г.2. Повторы, объединённые с другими замечаниями", ""]
    rows = merged_rows(run)
    if rows:
        out += ["| № | Кандидат | Источник | Объединён с | Основание |", "| :--- | :--- | :--- | :--- | :--- |"]
        out += ["| " + " | ".join(_cell(value) for value in row) + " |" for row in rows]
    else:
        out.append("Объединённых повторов нет.")
    out.append("")

    out += ["## Приложение Д. Покрытие анализа и ограничения", "", *_passes_table(run), ""]
    if run.scope_checks:
        out += ["Пункты собственного чек-листа или шаблона документа без ответа и описания процессов, которые программа "
                "передала проходу полноты, с его явной оценкой: нужна ли тема для объёма этого документа и раскрыта ли она.", "",
                "| " + " | ".join(SCOPE_HEADER) + " |", "| " + " | ".join(":---" for _ in SCOPE_HEADER) + " |"]
        out += ["| " + " | ".join(_cell(value) for value in row) + " |" for row in scope_rows(run)]
        out.append("")
    unproven = sum(assessment.status is Status.UNCERTAIN and not assessment.finding_ids
                   for review in run.reviews for assessment in review.assessments)
    out += [f"- Статусов «требует уточнения» без подтверждённого замечания: {unproven}.",
            *(f"- {line}" for line in unchecked_lines(run)),
            f"- Текста с формулировкой обязательства вне выделенных требований: {len(run.uncovered_normative)}.",
            f"- {limitations(run)}", ""]

    out += ["## Приложение Е. Методика", "",
            "**Критерии.** Названия критериев взяты из перечней ISO/IEC/IEEE 29148:2018 (п. 5.2.5 — отдельное требование, "
            "п. 5.2.6 — набор требований) и IEEE Std 830-1998 (п. 4.3). Формулировки ниже — рабочая трактовка агента, "
            "а не цитаты стандартов; отчёт не является сертификацией соответствия стандартам.", "",
            "| Критерий | Уровень | Источник перечня | Что проверяется |", "| :--- | :--- | :--- | :--- |"]
    for criterion in (*INDIVIDUAL, *SET):
        level = "требование" if criterion.scope == "requirement" else "набор"
        out.append(f"| {criterion.title} | {level} | {'; '.join(criterion.sources)} | {_cell(ALL[criterion.id].meaning)} |")
    out += ["",
            "**Как получен отчёт.** 1) Документ разобран на блоки с номерами строк (страниц); программа извлекла факты: суммы и "
            "единицы, проценты, диапазоны, сроки и периоды, ограничения частоты, статусы и переходы, методы и поля интерфейса, "
            "идентификаторы и ссылки. 2) Модель выделила требования; программа проверила каждое место и идентификатор. "
            "3) Модель оценила каждое требование по 9 критериям. 4) Набор проверен целевыми проходами: критерии приёмки против "
            "правил, согласованность правил и величин, контракт интерфейса, полнота и прослеживаемость"
            + (" (каждый пункт собственного чек-листа документа без ответа и каждое описание процесса получили явную оценку: "
               "нужна ли тема и раскрыта ли она)" if run.scope_checks else "")
            + "; программа заранее подобрала пары требований по общим терминам, фактам и ссылкам, а пары без ответа модели "
            "запрашивались повторно один раз. 5) Детерминированные правила проверили арифметику примеров, "
            "дубли и висячие ссылки, коды ответа и их подписи, семантику методов HTTP, типы полей, единицы денег, диапазоны, "
            "пустые разделы и переходы статусов. 6) Каждая цитата проверена по исходнику: в отчёт попадает текст, вырезанный из "
            "документа (предложение целиком); цитата короче 6 знаков принимается, только если это целая ячейка или блок. "
            + ("7) Кандидаты с подтверждёнными цитатами прошли семантическую проверку: независимый критик пытался опровергнуть "
               "каждый по всему документу (с подсказками программы о возможных опровержениях), а противоречие, которое "
               "опровергается арифметикой примера, отклоняется программой. Похожие кандидаты (общие места и слова) критик "
               "рассматривал вместе; повтор одной проблемы сливается с опубликованным замечанием вместе с цитатами, а "
               "противоположные вердикты похожих кандидатов сверяются отдельным запросом — несогласованное остаётся вопросом. "
               "Опровергнуть кандидата критик может только текстом документа; если документ прямого ответа не даёт, кандидат "
               "публикуется как вопрос владельцу, а не отклоняется. "
               if any(record.id == "critic" for record in run.passes) else f"7) {NO_CRITIC_STEP[0].upper()}{NO_CRITIC_STEP[1:]}. ")
            + (f"8) {repeat_step(run)[0].upper()}{repeat_step(run)[1:]}. 9) " if repeat_step(run) else "8) ")
            + "Критичность, статусы, количества и вывод вычислены программно.", "",
            "**Критичность (вычисляется кодом).** Критичная — дефект подтверждён семантически, все цитаты найдены, части документа "
            "требуют несовместимого поведения или реализация/приёмка без решения невозможна, И возможны неверные суммы, уведомления "
            "клиенту или риски безопасности, И последствие затрагивает основной бизнес-сценарий документа при обычной работе (а не "
            "только ветку ошибки или редкий крайний случай; граница, которую обычная работа пересекает постоянно, — смена "
            "периода, порог, ради которого функция существует, — относится к основному сценарию, а граничное условие не "
            "снижает критичность, если возможны неверные суммы или уведомления при несовместимых требованиях или "
            "невозможности реализации); число процитированных мест на критичность не влияет. Существенная — "
            "есть хотя бы одно из этих последствий. Незначительная — остальное, только неточность формулировки или "
            "последствие для оформления, метаданных или значений конфигурации без вреда клиенту и деньгам. Рекомендация — в документе нет ошибки. Уверенность, указанная моделью, не считается "
            "вероятностью; низкая уверенность только запрещает критичность.", "",
            "**Вывод о готовности.** НЕ ГОТОВ — есть подтверждённый критичный дефект; ГОТОВ С УСЛОВИЯМИ — есть существенные дефекты, "
            "открытые вопросы владельцу, непроверенные замечания или сомнения модели без подтверждения; ГОТОВ — только "
            "незначительные дефекты и рекомендации; АНАЛИЗ НЕ ЗАВЕРШЁН — часть документа или проходов не обработана.", "",
            "**Что в отчёте проверено по исходному тексту.** Пояснения, описания последствий и предложения по исправлению — "
            "текст модели: по исходному документу проверяются только цитаты (место и дословность), а не эти формулировки. "
            "Их нужно читать как мнение модели, подтверждённое цитатами.", ""]
    if run.llm_calls:
        out += ["**Обращения к модели в этом прогоне:**", "",
                "| Этап | Модель | Источник | Попыток (неудачных) | Время, с | Токены: запрос / ответ / рассуждение / всего |",
                "| :--- | :--- | :--- | :---: | :---: | :--- |"]
        for record in run.llm_calls:
            usage = " / ".join("—" if value is None else str(value) for value in
                               (record.prompt_tokens, record.output_tokens, record.thinking_tokens, record.total_tokens))
            flags = (" (повтор после ошибки схемы)" if record.repaired else "") + (" (из записи)" if record.resumed else "") + (
                f" (ошибка: {_cell(record.error)})" if record.failed else "")
            out.append(f"| {record.stage}{flags} | `{record.model}` | {record.source} | {record.attempts} ({record.failed_attempts}) "
                       f"| {record.duration_s} | {usage} |")
        out.append("")
        if run.passport.usage and run.passport.usage.by_stage:
            out += ["| Группа этапов | Вызовов | Попыток (неудачных) | Время, с | Токенов |", "| :--- | :---: | :---: | :---: | :---: |"]
            for stage in run.passport.usage.by_stage:
                out.append(f"| {stage.stage_group} | {stage.calls} | {stage.attempts} ({stage.failed_attempts}) | {stage.duration_s} "
                           f"| {'—' if stage.total_tokens is None else stage.total_tokens} |")
            out.append("")
    return "\n".join(out).rstrip() + "\n"


def render_input_failure(document_name: str, code: str, message: str, hint: str | None, created_at: str,
                         version: str, removed: list[str] | None = None) -> str:
    """Diagnostic report for a document that could not be read (organizers, kick-off: a clear diagnosis in the
    report, not a crash). Nothing was analysed and no model request was sent, so no verdict is given."""
    out = [
        "# Отчёт ReqSentinel AI: проверка не выполнялась", "",
        "**Итог: ПРОВЕРКА НЕ ВЫПОЛНЯЛАСЬ — документ не удалось прочитать.** Требования не выделялись и не оценивались, "
        "вывод о готовности документа не делается. Обращений к модели не было, квота не расходовалась.", "",
        "## Диагностика", "",
        "| Поле | Значение |", "| :--- | :--- |",
        f"| Документ | {_cell(document_name)} |",
        f"| Код ошибки | {_cell(code)} |",
        f"| Что произошло | {_cell(message)} |",
        f"| Что сделать | {_cell(hint)} |",
        f"| Время | {_cell(created_at)} |",
        f"| Агент | ReqSentinel AI {_cell(version)} |", "",
        "## Что проверено", "",
        "- Документ передан детерминированному модулю чтения; на этом шаге произошла ошибка, указанная выше.",
        "- Ни одно требование не проверялось: отсутствие замечаний в этом отчёте ничего не говорит о качестве документа.",
        "- Поддерживаемые форматы: PDF с текстовым слоем, Markdown, текст в UTF-8. Сканы без текстового слоя (нужен OCR) "
        "не распознаются.", "",
    ]
    if removed:
        out += ["## Файлы прежнего прогона", "",
                "Файлы по путям этого запуска остались от прежнего прогона и удалены, чтобы не смешивать его результат "
                "с этой диагностикой: " + ", ".join(_code(name) for name in removed) + ".", ""]
    return "\n".join(out).rstrip() + "\n"
