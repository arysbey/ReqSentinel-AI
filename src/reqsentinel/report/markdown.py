"""Russian Markdown report. A pure function of the validated `AnalysisRun` — no model text is added here."""
from __future__ import annotations

from ..models import (
    AnalysisRun,
    BlockRole,
    Finding,
    Readiness,
    RunMode,
    SourceSpan,
    Status,
)
from ..rubric import ALL, INDIVIDUAL, SET, title
from ..textnorm import shorten

STATUS_MARK = {Status.PASS: "✓", Status.FAIL: "✗", Status.UNCERTAIN: "?", Status.NOT_APPLICABLE: "—"}
STATUS_RU = {Status.PASS: "выполнен", Status.FAIL: "нарушен", Status.UNCERTAIN: "требует уточнения", Status.NOT_APPLICABLE: "неприменим"}
SEVERITY_RU = {"critical": "критичная", "major": "существенная", "minor": "незначительная", "info": "рекомендация"}
VERDICT_RU = {
    Readiness.READY: "ГОТОВ — по документу можно начинать разработку и тестирование",
    Readiness.READY_WITH_CONDITIONS: "ГОТОВ С УСЛОВИЯМИ — начинать можно после устранения перечисленных дефектов",
    Readiness.NOT_READY: "НЕ ГОТОВ — начинать разработку и тестирование по документу нельзя",
    Readiness.INCOMPLETE: "АНАЛИЗ НЕ ЗАВЕРШЁН — вывод о готовности не делается",
}
TYPE_RU = {
    "ambiguity": "двусмысленность", "unverifiable": "непроверяемость", "incomplete": "неполная формулировка",
    "contradiction": "противоречие", "inconsistency": "несогласованность", "omission": "пропуск",
    "not_singular": "несколько требований в одном", "design_constraint": "лишнее проектное решение",
    "infeasible": "неосуществимость", "incorrect": "некорректность", "unnecessary": "избыточное требование",
    "traceability_gap": "разрыв прослеживаемости", "terminology": "терминология", "redundancy": "дублирование",
    "nonconforming": "нарушение оформления", "other": "прочее",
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
VERIFICATION_RU = {"verified": "подтверждено: все цитаты найдены в исходном тексте",
                   "partially_verified": "подтверждено частично: опубликованы только найденные цитаты",
                   "rejected": "не подтверждено"}


def _text(value: str | None) -> str:
    """Model- or document-derived text on one line, unable to open HTML or start a new Markdown block."""
    return " ".join((value or "").split()).replace("<", "&lt;")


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
    return f"**{finding.id}** [{SEVERITY_RU[finding.severity.value]}] {_text(finding.title)}"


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
    resumed = (f"; из них {p.resumed_calls} ответ(ов) взято из записи прерванного живого прогона (--resume)"
               if p.resumed_calls else "")
    tokens = run.summary.llm_total_tokens
    rows = [
        ("Документ", f"`{p.document_name}`" + (f" — «{p.document_title}»" if p.document_title else "")),
        ("SHA-256 входного файла", f"`{p.document_sha256}`"),
        ("Формат и объём", f"{p.document_format}, {volume}, {document.size_bytes} байт, блоков текста: {len(document.blocks)}"),
        ("Дата и время прогона", f"{p.started_at} — {p.finished_at or '—'} ({p.duration_s} с)"),
        ("Модель", f"{p.provider}, основная `{p.model}`; фактически отвечали: {actual}"),
        ("Режим", f"**{p.mode}**"),
        ("Агент", f"{p.agent_name}, версия {version}"),
        ("Версия рубрики критериев", p.rubric_version),
        ("Идентификатор прогона", f"`{p.run_id}`"),
        ("Статус завершения", "прогон завершён полностью" if p.status == "COMPLETED" else "**прогон завершён не полностью**"),
        ("Обращений к модели", f"{run.summary.llm_requests}" + (f", токенов всего: {tokens}" if tokens is not None else "") + resumed),
    ]
    lines = ["| Параметр | Значение |", "| :--- | :--- |"] + [f"| {name} | {_cell(value)} |" for name, value in rows]
    if p.mode is not RunMode.LIVE:
        lines = [f"> **Внимание.** Отчёт сформирован в режиме {p.mode}: это не результат живого обращения к LLM "
                 "и он не может сдаваться как итоговый отчёт агента.", "", *lines]
    for warning in document.warnings:
        lines += ["", f"> Предупреждение при чтении документа: {warning}"]
    return lines


def _finding_card(run: AnalysisRun, finding: Finding) -> list[str]:
    requirements = ", ".join(_req_label(run, req_id) for req_id in finding.requirement_ids) or "набор в целом"
    lines = [
        f"### {finding.id}. {_text(finding.title)}", "",
        f"- **Критичность:** {SEVERITY_RU[finding.severity.value]}",
        f"- **Критерий:** {title(finding.criterion)} · **Тип дефекта:** {TYPE_RU.get(finding.type.value, finding.type.value)}"
        f" · **Уровень:** {'набор требований' if finding.scope.value == 'set' else 'отдельное требование'}",
        f"- **Требования:** {requirements}",
        "- **Доказательства из документа:**",
    ]
    lines += [f"  - {_quote(span)}" for span in finding.verified_spans]
    lines.append(f"- **В чём дефект:** {_text(finding.explanation)}")
    if finding.inspected_scope:
        lines.append(f"- **Где искали недостающее:** {_text(finding.inspected_scope)}")
    if finding.impact:
        lines.append(f"- **Чем грозит:** {_text(finding.impact)}")
    if finding.suggestion:
        lines.append(f"- **Предложение по исправлению (вариант агента):** {_text(finding.suggestion)}")
    confidence = f", уверенность модели {finding.confidence:.2f}" if finding.confidence is not None else ""
    lines.append(f"- **Проверка доказательств:** {VERIFICATION_RU[finding.verification.value]}{confidence}")
    lines += [f"  - {_text(note)}" for note in finding.verification_notes]
    return lines + [""]


def render_markdown(run: AnalysisRun) -> str:
    summary = run.summary
    readiness = run.readiness
    by_id = {finding.id: finding for finding in run.findings}
    out: list[str] = [f"# Отчёт о проверке требований: {_text(run.passport.document_title or run.passport.document_name)}", ""]
    out += ["Отчёт сформирован автоматически агентом ReqSentinel AI. У каждого нарушения есть цитата, вырезанная из исходного "
            "текста документа, с указанием места: она доказывает, где находится спорный текст, но сам вывод остаётся оценкой "
            "модели и требует взгляда человека. Количества и вывод о готовности вычислены программно.", ""]

    out += ["## 1. Паспорт прогона", "", *_passport(run), ""]

    out += ["## 2. Краткий вывод", "", f"**{VERDICT_RU[readiness.verdict]}.**", ""]
    out += [f"- {reason}" for reason in readiness.reasons]
    severity = summary.findings_by_severity
    out += ["", f"Требований выделено: **{summary.requirements_total}**. Подтверждённых нарушений: **{summary.findings_total}** "
            f"(критичных {severity.get('critical', 0)}, существенных {severity.get('major', 0)}, "
            f"незначительных {severity.get('minor', 0)}, рекомендаций {severity.get('info', 0)}).", ""]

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
    out += ["", f"Покрытие текста: всего блоков {summary.blocks_total}; из них {coverage}.", ""]
    unclassified = [block for block in run.document.blocks if run.block_roles.get(block.id) is BlockRole.UNCLASSIFIED]
    if unclassified:
        listed = "; ".join(f"{block.location()}: «{shorten(block.text, 60)}»" for block in unclassified[:15])
        out += [f"Блоки, которые модель не отнесла ни к требованиям, ни к вспомогательному тексту ({len(unclassified)}): {listed}.", ""]

    # ------------------------------------------------------------------ per requirement
    out += ["## 4. Проверка каждого требования", "",
            "Обозначения: ✓ — критерий выполнен; ✗ — нарушение подтверждено цитатой; ? — требуется уточнение у владельца "
            "или модель отметила проблему без подтверждённого доказательства; — — критерий неприменим.", "",
            "| Требование | " + " | ".join(criterion.short for criterion in INDIVIDUAL) + " | Нарушения |",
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
        problems = [assessment for assessment in review.assessments if assessment.status in (Status.FAIL, Status.UNCERTAIN)]
        if not problems:
            out += ["Нарушений по критериям не выявлено.", ""]
            continue
        for assessment in problems:
            if assessment.finding_ids:
                for finding_id in assessment.finding_ids:
                    finding = by_id[finding_id]
                    places = "; ".join(_quote(span, 160) for span in finding.verified_spans)
                    out.append(f"- **{title(assessment.criterion)} — {STATUS_RU[assessment.status]}.** {_finding_ref(finding)}. {places}")
            else:
                out.append(f"- **{title(assessment.criterion)} — {STATUS_RU[assessment.status]}.** {_text(assessment.note)}")
        out.append("")

    # ------------------------------------------------------------------ set
    out += ["## 5. Проверка всего набора требований", "",
            "| Критерий набора | Результат | Комментарий | Нарушения |", "| :--- | :--- | :--- | :--- |"]
    for assessment in run.set_assessments:
        out.append(f"| {title(assessment.criterion)} | {STATUS_MARK[assessment.status]} {STATUS_RU[assessment.status]} "
                   f"| {_cell(assessment.note)} | {', '.join(assessment.finding_ids) or '—'} |")
    out.append("")
    set_findings = [finding for finding in run.findings if finding.scope.value == "set"]
    if set_findings:
        out += ["Нарушения, видимые только при сопоставлении разных мест документа:", ""]
        for finding in set_findings:
            places = "; ".join(_quote(span, 160) for span in finding.verified_spans)
            out.append(f"- {_finding_ref(finding)} ({TYPE_RU.get(finding.type.value, finding.type.value)}). {places}")
        out.append("")
    elif run.set_assessments:
        out += ["Нарушений на уровне набора не подтверждено.", ""]

    # ------------------------------------------------------------------ summary
    out += ["## 6. Сводка", "", "| Показатель | Значение |", "| :--- | :--- |",
            f"| Требований выделено | {summary.requirements_total} |",
            f"| Требований с подтверждёнными нарушениями | {summary.requirements_with_violations} |",
            f"| Подтверждённых нарушений всего | {summary.findings_total} |",
            f"| — на уровне отдельных требований | {summary.findings_requirement_scope} |",
            f"| — на уровне набора | {summary.findings_set_scope} |",
            f"| Критичных / существенных / незначительных / рекомендаций | {severity.get('critical', 0)} / {severity.get('major', 0)} / "
            f"{severity.get('minor', 0)} / {severity.get('info', 0)} |",
            f"| Кандидатов от модели всего / отклонено проверкой | {summary.candidates_total} / {summary.candidates_rejected} |",
            f"| Цитат проверено / подтверждено исходным текстом | {summary.evidence_total} / {summary.evidence_verified} |", ""]
    if summary.findings_by_type:
        types = ", ".join(f"{TYPE_RU.get(name, name)} — {count}" for name, count in sorted(summary.findings_by_type.items(), key=lambda item: -item[1]))
        out += [f"По типам дефектов: {types}.", ""]
    out += ["**Критичные дефекты:**", ""]
    critical = [by_id[finding_id] for finding_id in summary.critical_finding_ids]
    if critical:
        for finding in critical:
            places = "; ".join(dict.fromkeys(span.location for span in finding.verified_spans))
            out.append(f"- {_finding_ref(finding)} — {TYPE_RU.get(finding.type.value, finding.type.value)}; {places}.")
    else:
        out.append("- Критичных дефектов не подтверждено.")
    out.append("")

    # ------------------------------------------------------------------ verdict
    out += ["## 7. Итог", "", f"**{VERDICT_RU[readiness.verdict]}.**", ""]
    out += [f"- {reason}" for reason in readiness.reasons]
    out.append("")
    if readiness.fix_first:
        out += ["**Что исправить в первую очередь:**", ""]
        for position, finding_id in enumerate(readiness.fix_first, start=1):
            finding = by_id[finding_id]
            places = "; ".join(dict.fromkeys(span.location for span in finding.verified_spans))
            action = f" {_text(finding.suggestion)}" if finding.suggestion else ""
            out.append(f"{position}. {_finding_ref(finding)} ({places}).{action}")
        out.append("")

    # ------------------------------------------------------------------ appendices
    out += ["## Приложение А. Детали нарушений", ""]
    if run.findings:
        for finding in run.findings:
            out += _finding_card(run, finding)
    else:
        out += ["Подтверждённых нарушений нет.", ""]

    questions = [finding for finding in run.findings if finding.owner_question]
    out += ["## Приложение Б. Очередь решений для владельца требований", "",
            "Вопросы, на которые должен ответить владелец документа или аналитик. Варианты — предложения агента, а не принятые решения.", ""]
    if questions:
        for number, finding in enumerate(questions, start=1):
            question = finding.owner_question
            out += [f"**{number}. {_text(question.question)}** (к {finding.id})", ""]
            if question.why_it_matters:
                out.append(f"- Почему важно: {_text(question.why_it_matters)}")
            out += [f"- Место в документе: {_quote(span, 160)}" for span in finding.verified_spans]
            out += [f"- Вариант {index}: {_text(option)}" for index, option in enumerate(question.options, start=1)]
            if question.acceptance_scenario:
                out.append(f"- Сценарий приёмки для закрепления решения: {_text(question.acceptance_scenario)}")
            out.append("")
    else:
        out += ["Вопросов нет.", ""]

    out += ["## Приложение В. Журнал проверки доказательств", "",
            f"Модель предложила кандидатов: {summary.candidates_total}. Опубликовано после проверки: {summary.findings_total}. "
            f"Отклонено: {summary.candidates_rejected}. Отклонённые кандидаты не считаются нарушениями и приведены для прозрачности.", ""]
    if run.rejected_findings:
        out += ["| № | Кандидат | Требования | Причина отклонения |", "| :--- | :--- | :--- | :--- |"]
        for finding in run.rejected_findings:
            out.append(f"| {finding.id} | {_cell(finding.title)} | {_cell(', '.join(finding.requirement_ids))} | {_cell(' '.join(finding.verification_notes))} |")
        out.append("")

    out += ["## Приложение Г. Методика", "",
            "**Критерии.** Названия критериев взяты из перечней ISO/IEC/IEEE 29148:2018 (п. 5.2.5 — отдельное требование, "
            "п. 5.2.6 — набор требований) и IEEE Std 830-1998 (п. 4.3). Формулировки ниже — рабочая трактовка агента, "
            "а не цитаты стандартов; отчёт не является сертификацией соответствия стандартам.", "",
            "| Критерий | Уровень | Источник перечня | Что проверяется |", "| :--- | :--- | :--- | :--- |"]
    for criterion in (*INDIVIDUAL, *SET):
        level = "требование" if criterion.scope == "requirement" else "набор"
        out.append(f"| {criterion.title} | {level} | {'; '.join(criterion.sources)} | {_cell(ALL[criterion.id].meaning)} |")
    out += ["",
            "**Как получен отчёт.** 1) Документ разобран на блоки с номерами строк (страниц). 2) Модель выделила требования; "
            "программа проверила, что каждый указанный блок и идентификатор существуют в тексте. 3) Модель оценила каждое требование "
            "и набор в целом. 4) Программа проверила каждую цитату: блок существует, фрагмент найден в нём; в отчёт попадает текст, "
            "вырезанный из исходника (предложение целиком), а не написанный моделью. Цитата короче 6 знаков принимается, только "
            "если это целая ячейка или блок. Замечание к требованию должно опираться на его собственный текст. Противоречие "
            "публикуется только при двух подтверждённых местах. "
            "5) Кандидаты без подтверждения отклонены (Приложение В). 6) Итоговые статусы, количества и вывод вычислены программно.", "",
            "**Критичность.** Критичная — реализация или тестирование невозможны либо части документа требуют несовместимого поведения; "
            "существенная — вероятны переделки, неверное поведение в реальном сценарии или непроверяемое обязательство; "
            "незначительная — локальная неясность; рекомендация — необязательное улучшение. Критичность предлагает модель; программа "
            "снижает её до существенной при уверенности ниже 0,5 или частично подтверждённых цитатах.", "",
            "**Вывод о готовности.** НЕ ГОТОВ — есть хотя бы один подтверждённый критичный дефект; ГОТОВ С УСЛОВИЯМИ — критичных нет, "
            "есть существенные либо остались замечания модели без подтверждения; ГОТОВ — только незначительные и рекомендации и нет "
            "неподтверждённых замечаний; АНАЛИЗ НЕ ЗАВЕРШЁН — часть документа или этапов не обработана.", "",
            "**Ограничения.** Проверка статическая и автоматическая: оценивается текст документа, а не предметная область за его пределами. "
            "Совпадение цитаты с исходником подтверждает место, но не гарантирует верность вывода модели — решение остаётся за человеком. "
            "Результаты модели могут отличаться между прогонами.", ""]
    if run.llm_calls:
        out += ["**Обращения к модели в этом прогоне:**", "",
                "| Этап | Модель | Попыток | Время, с | Токены: запрос / ответ / рассуждение / всего |", "| :--- | :--- | :---: | :---: | :--- |"]
        for record in run.llm_calls:
            usage = " / ".join("—" if value is None else str(value) for value in
                               (record.prompt_tokens, record.output_tokens, record.thinking_tokens, record.total_tokens))
            out.append(f"| {record.stage}{' (повтор после ошибки схемы)' if record.repaired else ''}{' (из записи)' if record.resumed else ''} | `{record.model}` | {record.attempts} | {record.duration_s} | {usage} |")
        out.append("")
    return "\n".join(out).rstrip() + "\n"
