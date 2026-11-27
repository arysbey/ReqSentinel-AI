"""Pipeline orchestration. The CLI and any UI call `analyse()`; there is one analysis engine.

Order: parse → deterministic facts and rules → extraction → review of each requirement → focused set passes
→ anchor verification (already done per candidate) → semantic check (arithmetic guard + LLM critic) →
severity by code → de-duplication → statuses, counts and the readiness verdict by code.

When the model service stops answering (exhausted quota, unavailability after bounded retries and the
explicit fallback chain, or the run's own request budget) the run does NOT crash and does NOT invent output:
the remaining model stages are skipped and recorded, deterministic results are kept, the verdict becomes
INCOMPLETE_ANALYSIS and every answer received so far stays in the trace for --resume.
"""
from __future__ import annotations

import subprocess
import time
import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from .. import __version__
from ..analysis.facts import collect
from ..analysis.graph import build_model
from ..analysis.rules import RULE_IDS, run_rules
from ..config import Settings
from ..errors import LLMError
from ..ingest import load_document
from ..llm.base import Budget, Provider, StructuredClient, load_resume, provider_id_of
from ..models import (
    AnalysisPass,
    AnalysisRun,
    BlockKind,
    BlockRole,
    CostSummary,
    CriterionAssessment,
    Document,
    Finding,
    PassStatus,
    RunMode,
    RunPassport,
    SemanticCheck,
    SemanticVerdict,
    StageUsage,
    Status,
    UsageSummary,
)
from ..provenance import engine_fingerprint, loaded_engine_fingerprint
from ..rubric import RUBRIC_VERSION, SET_IDS
from .consolidate import consolidate
from .critic import STOP_ERRORS, critique
from .decide import decide, order_and_number, settle_scope, summarise
from .extract import NORMATIVE, extract_requirements, uncovered_normative
from .narrowing import sweep
from .refs import humanize_references
from .severity import assign_severity
from .stages import (
    NO_PROOF_NOTE,
    NOT_REVIEWED_NOTE,
    WHOLE_ID,
    WHOLE_TITLE,
    acceptance_pass,
    coverage_pass,
    interface_pass,
    logic_pass,
    review_requirements,
    scope_observations,
    settle_statuses,
    whole_document_pass,
)
from .verify import block_owners, deduplicate, rule_finding, settle_single_place

Progress = Callable[[str], None]
MAX_UNCLASSIFIED_SHARE = 0.25  # above this the model's split of the document is not trusted as complete
UNCONFIRMED_BY_READING_NOTE = ("(Сомнение прохода по отдельным требованиям; целостное чтение документа замечанием его не "
                               "подтвердило: нарушением не считается, требует взгляда человека.)")
MAX_NOT_CHECKED_SHARE = 0.25  # above this share of candidates without a semantic verdict the analysis is incomplete
VERDICT_RU = {
    SemanticVerdict.CONTRADICTED_BY_SOURCE: "опровергнуто текстом документа",
    SemanticVerdict.INSUFFICIENT_EVIDENCE: "цитаты не доказывают утверждение",
    SemanticVerdict.DUPLICATE: "дубликат другого замечания",
}
RULE_COUNT = len(RULE_IDS)
loaded_engine_fingerprint()  # taken when the engine is imported, i.e. the code this process will run


def git_revision(root: Path | None = None) -> tuple[str | None, bool | None]:
    """Commit of the agent's own source tree, if it is run from a Git checkout."""
    root = root or Path(__file__).resolve().parents[3]
    if not (root / ".git").exists():
        return None, None
    try:
        commit = subprocess.run(["git", "-C", str(root), "rev-parse", "--short=12", "HEAD"], capture_output=True,
                                text=True, timeout=10, check=True).stdout.strip()
        status = subprocess.run(["git", "-C", str(root), "status", "--porcelain"],  # untracked files count; artifacts/ is gitignored
                                capture_output=True, text=True, timeout=10, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None, None
    return commit or None, bool(status)


def _title(document: Document) -> str | None:
    for block in document.blocks:
        if block.kind is BlockKind.HEADING:
            return block.text
    return None


def _stage_group(stage: str) -> str:
    for prefix in ("review", "critic"):
        if stage.startswith(prefix + "_"):
            return prefix
    return stage


def usage_summary(client: StructuredClient, budget: Budget, provider: Provider, settings: Settings) -> UsageSummary:
    usage = UsageSummary(max_requests=settings.max_requests, max_total_tokens=settings.max_total_tokens,
                         output_allowance=settings.max_output_tokens if provider.mode is RunMode.LIVE else 0,
                         budget_exhausted=budget.exhausted, token_overrun=budget.token_overrun,
                         cancelled=budget.cancelled)
    if provider.mode is RunMode.LIVE:
        attempts = budget.attempts
        usage.fresh_attempts = len(attempts)
        usage.fresh_failed_attempts = budget.failed_attempts
        usage.fresh_successful_calls = sum(attempt.outcome == "ok" for attempt in attempts)
        usage.fresh_prompt_tokens = sum(attempt.prompt_tokens or 0 for attempt in attempts)
        usage.fresh_output_tokens = sum(attempt.output_tokens or 0 for attempt in attempts)
        usage.fresh_thinking_tokens = sum(attempt.thinking_tokens or 0 for attempt in attempts)
        usage.fresh_total_tokens = budget.observed_tokens
        usage.fresh_cached_tokens = sum(attempt.cached_tokens or 0 for attempt in attempts)
        usage.fresh_cache_write_tokens = sum(record.cache_write_tokens or 0 for record in client.records
                                             if record.source == "live")
        usage.fresh_usage_complete = budget.usage_known
        usage.estimated_tokens_without_usage = budget.estimated_tokens
        guard = getattr(provider, "cost_guard", None)
        if guard is not None:
            usage.cost = CostSummary(**guard.summary())
    elif provider.mode is RunMode.MOCK:
        usage.mock_calls = budget.requests
    resumed = [record for record in client.records if record.source == "resumed"]
    usage.resumed_calls = len(resumed)
    usage.resumed_total_tokens = sum(record.total_tokens or 0 for record in resumed)
    replayed = [record for record in client.records if record.source == "replay"]
    usage.replayed_calls = len(replayed)
    usage.replayed_total_tokens = sum(record.total_tokens or 0 for record in replayed)
    usage.fallback_events = [f"{event['stage']}: {event['from']} → {event['to']} ({event['reason']})"
                             for event in getattr(provider, "fallback_events", [])]
    groups: dict[str, StageUsage] = {}
    for record in client.records:
        group = groups.setdefault(_stage_group(record.stage), StageUsage(stage_group=_stage_group(record.stage)))
        group.calls += 1
        group.attempts += record.attempts
        group.failed_attempts += record.failed_attempts
        group.duration_s = round(group.duration_s + record.duration_s, 2)
        if group.total_tokens is not None:
            group.total_tokens = None if record.total_tokens is None and not record.failed else group.total_tokens + (record.total_tokens or 0)
    usage.by_stage = list(groups.values())
    return usage


def analyse(input_path: str | Path, settings: Settings, provider: Provider, *, trace_dir: Path | None = None,
            resume: bool = False,
            progress: Progress = lambda message: None, sleep: Callable[[float], None] = time.sleep,
            cancel_check: Callable[[], str | None] | None = None) -> AnalysisRun:
    """Run the whole analysis. `cancel_check` is polled before every model request; a non-empty answer stops the
    run at that request boundary and the result is an INCOMPLETE run with everything obtained so far."""
    started = datetime.now().astimezone()
    clock = time.monotonic()
    progress("Чтение и разбор документа…")
    document = load_document(input_path)
    for warning in document.warnings:
        progress(f"Предупреждение: {warning}")

    commit, dirty = git_revision()
    loaded = loaded_engine_fingerprint()
    if loaded != engine_fingerprint():
        # The process runs the engine it imported earlier; the files (and maybe the commit) changed since. The passport
        # records the loaded engine and an unknown tree state, so the release check cannot accept this report.
        dirty = None
        progress("Предупреждение: файлы движка изменились после запуска процесса; происхождение отчёта не подтверждается "
                 "(перезапустите сервер перед итоговым прогоном)")
    run_id = f"{started.strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:6]}"
    passport = RunPassport(
        run_id=run_id, started_at=started.isoformat(timespec="seconds"), document_name=document.name,
        document_title=_title(document), document_sha256=document.sha256, document_format=document.format,
        agent_version=__version__, git_commit=commit, git_dirty=dirty, engine_fingerprint=loaded,
        mode=provider.mode, provider=provider.name, provider_id=provider_id_of(provider),
        model=provider.model, generation=getattr(provider, "generation", None), rubric_version=RUBRIC_VERSION,
    )
    bind_run = getattr(provider, "bind_run", None)
    if bind_run is not None:  # paid providers tag every ledger entry with the run it belongs to
        bind_run(run_id)
    run = AnalysisRun(passport=passport, document=document)
    budget = Budget(settings.max_requests, settings.max_total_tokens, cancel_check=cancel_check)
    client = StructuredClient(
        provider=provider, budget=budget, min_interval_s=settings.min_interval_s,
        trace_dir=(trace_dir / run_id) if trace_dir else None, sleep=sleep,
        resume=load_resume(trace_dir) if resume and trace_dir else {}, run_started=clock,
    )
    incomplete: list[str] = []
    coverage: list[str] = []  # stage 5Ж: analytical coverage below a threshold, apart from failed requests

    def short_coverage(reason: str) -> None:
        incomplete.append(reason)
        coverage.append(reason)

    if not document.extraction_complete:
        short_coverage("Текст документа извлечён не полностью: " + " ".join(document.warnings))

    facts = collect(document)
    rule_candidates, relations = run_rules(document, facts)

    progress(f"Выделение требований ({len(document.blocks)} блоков текста)…")
    extract_failure: LLMError | None = None
    try:
        run.requirements, run.block_roles, notes = extract_requirements(client, document)
    except LLMError as exc:  # no extraction: the run is INCOMPLETE with zero requirements, deterministic rules still run
        extract_failure = exc
        run.requirements, run.block_roles, notes = [], {}, []
    for note in notes:
        progress(f"Замечание проверки структуры: {note}")
    progress(f"Выделено требований: {len(run.requirements)}.")

    content_blocks = [block for block in document.blocks if block.kind is not BlockKind.HEADING and not block.is_blank]
    unclassified = sum(role is BlockRole.UNCLASSIFIED for role in run.block_roles.values())
    if extract_failure is not None:
        pass  # already reported above; "the model found no requirements" would be a false statement
    elif not run.requirements:
        short_coverage("Модель не выделила ни одного требования, хотя в документе есть текст: такой результат нельзя "
                       "считать проверкой документа.")
    elif content_blocks and unclassified / len(content_blocks) > MAX_UNCLASSIFIED_SHARE:
        short_coverage(f"Модель не отнесла ни к требованиям, ни к вспомогательному тексту {unclassified} из "
                       f"{len(content_blocks)} содержательных блоков: покрытие документа не подтверждено.")
    run.uncovered_normative = uncovered_normative(document, run.requirements, run.block_roles)
    # Template and metadata text is excluded from the obligation check (checklists say «Да / Нет / Не требуется»), but the
    # role comes from the model: blocks it put there despite obligation wording are listed for a human to confirm.
    masked = [block.id for block in document.blocks
              if run.block_roles.get(block.id) in (BlockRole.TEMPLATE, BlockRole.METADATA) and NORMATIVE.search(block.text)]
    owners = block_owners(run.requirements)
    by_id = {requirement.id: requirement for requirement in run.requirements}
    passes: list[AnalysisPass] = [AnalysisPass(
        id="extract", title="Выделение требований", method="llm",
        status=PassStatus.FAILED if extract_failure is not None else PassStatus.DONE, stage="extract",
        unit_name="содержательных блоков", units_total=len(content_blocks),
        units_checked=0 if extract_failure is not None else len(content_blocks) - unclassified,
        reason=f"{extract_failure.code}: {extract_failure.message}" if extract_failure is not None else None,
        notes=([f"Текст с формулировкой обязательства вне выделенных требований: {len(run.uncovered_normative)}."]
               if run.uncovered_normative else [])
        + ([f"Блоков с формулировкой обязательства, которые модель отнесла к шаблону или служебным данным: {len(masked)} "
            f"({', '.join(masked[:12])}{' и др.' if len(masked) > 12 else ''}). Как требования они не проверялись; "
            "убедитесь, что это действительно служебный текст."] if masked else []))]

    stop = extract_failure if isinstance(extract_failure, STOP_ERRORS) else None
    candidates = []
    if run.requirements:
        progress("Проверка каждого требования по критериям качества…")
        run.reviews, found, problems, stop = review_requirements(client, document, run.requirements,
                                                                 settings.review_batch_size, owners)
        # stage 5Р: with the whole-document reading on, it is the source of findings. The per-requirement pass still
        # assesses every requirement against the nine criteria (the table of the report), but its candidates are not
        # adjudicated or published: on the measured documents they were the main source of claims outside the labels
        # and added no labelled defect the whole reading had not found.
        primary = settings.whole_document
        if not primary:
            candidates.extend(found)
        incomplete.extend(problems)
        reviewed = sum(review.reviewed for review in run.reviews)
        passes.append(AnalysisPass(
            id="review_each", title="Проверка каждого требования (9 критериев)", method="llm",
            status=PassStatus.DONE if stop is None and reviewed == len(run.requirements) else PassStatus.FAILED,
            stage="review", unit_name="требований", units_total=len(run.requirements), units_checked=reviewed,
            reason=f"Остановлено: {stop.code}" if stop else None))
        model = build_model(document, run.requirements, facts)
        steps = [
            ("set_acceptance", "Критерии приёмки против правил",
             lambda: acceptance_pass(client, document, run.requirements, model, facts, relations, owners)),
            ("set_logic", "Согласованность правил, чисел, единиц, времени, статусов и терминов",
             lambda: logic_pass(client, document, run.requirements, model, facts, relations, owners)),
            ("set_interface", "Контракт интерфейса (API) и его соответствие остальному документу",
             lambda: interface_pass(client, document, run.requirements, facts, owners, model)),
        ]
        if primary:
            passes[-1].notes.append(
                f"Кандидатов в замечания от этого прохода: {len(found)}. В отчёт они не передаются: источник замечаний — "
                "целостное чтение документа; этот проход даёт оценку каждого требования по критериям.")
        for pass_id, title, step in steps:
            if primary:
                passes.append(AnalysisPass(id=pass_id, title=title, method="llm", status=PassStatus.NOT_APPLICABLE,
                                           reason="Заменён целостным чтением документа: отдельный запрос не выполнялся."))
                continue
            if stop is not None:
                passes.append(AnalysisPass(id=pass_id, title=title, method="llm", status=PassStatus.SKIPPED,
                                           reason=f"Не выполнялся: обращения к модели остановлены ({stop.code})."))
                continue
            progress(f"Анализ набора: {title.lower()}…")
            result = step()
            passes.append(result.record)
            candidates.extend(result.candidates)
            stop = stop or result.error
        observations = [f"уже выявлено детерминированной проверкой (не повторять): {candidate.title}"
                        for candidate in rule_candidates if candidate.mechanical]
        if stop is None:
            progress("Анализ набора: полнота, прослеживаемость, критерии набора…")
            result = coverage_pass(client, document, run.requirements, model, run.uncovered_normative, observations, owners,
                                   scope_observations(document, run.block_roles))
            passes.append(result.record)
            candidates.extend(result.candidates)
            run.set_assessments = result.assessments
            run.scope_checks = result.scope_checks
            stop = stop or result.error
        else:
            passes.append(AnalysisPass(id="set_review", title="Полнота, прослеживаемость и критерии набора", method="llm",
                                       status=PassStatus.SKIPPED,
                                       reason=f"Не выполнялся: обращения к модели остановлены ({stop.code})."))
            run.set_assessments = [CriterionAssessment(criterion=criterion, status=Status.UNCERTAIN, note=NOT_REVIEWED_NOTE)
                                   for criterion in SET_IDS]
        if settings.whole_document:  # stage 5П: one coherent reading of the whole document
            if stop is None:
                progress("Целостное чтение документа: дополнительные кандидаты…")
                result = whole_document_pass(client, document, run.requirements, owners)
                passes.append(result.record)
                candidates[0:0] = result.candidates  # first: an exact repeat keeps the whole-document wording
                if result.record.status is not PassStatus.DONE:
                    candidates.extend(found)  # the primary reading failed: fall back to the per-requirement candidates
                    passes[-1].notes.append("Целостное чтение не выполнено: в проверку переданы кандидаты прохода по "
                                            "отдельным требованиям.")
                stop = stop or result.error
            else:
                passes.append(AnalysisPass(id=WHOLE_ID, title=WHOLE_TITLE, method="llm", status=PassStatus.SKIPPED,
                                           reason=f"Не выполнялся: обращения к модели остановлены ({stop.code})."))

    # deterministic rules: every candidate goes through the same anchor verification
    rule_findings = []
    for candidate in rule_candidates:
        finding = rule_finding(document, candidate, by_id, owners)
        finding.found_by = "rules"
        if candidate.mechanical and finding.anchored:
            finding.semantic = SemanticCheck(verdict=SemanticVerdict.SUPPORTED, method="rule",
                                             reasoning="Утверждение проверено программой без участия модели.")
        rule_findings.append(finding)
    passes.append(AnalysisPass(id="rules", title="Детерминированные правила (числа, деньги, HTTP, идентификаторы, разделы, статусы)",
                               method="rules", status=PassStatus.DONE, unit_name="правил", units_total=RULE_COUNT,
                               units_checked=RULE_COUNT, candidates=len(rule_candidates),
                               notes=[f"Проверенных кодом соотношений (примеры расчётов): {len(relations)}."] if relations else []))

    rejected = [finding for finding in [*candidates, *rule_findings] if not finding.anchored]
    mechanical = [finding for finding in rule_findings if finding.anchored and finding.semantic is not None]
    for number, finding in enumerate(mechanical, start=1):
        finding.candidate_id = f"R{number:02d}"
    to_check, duplicates = deduplicate([finding for finding in [*candidates, *rule_findings]
                                        if finding.anchored and finding.semantic is None])
    progress(f"Семантическая проверка кандидатов: {len(to_check)}…")
    outcome = critique(client, document, run.requirements, to_check, mechanical, relations, stop_before=stop is not None)
    critic_status = (PassStatus.NOT_APPLICABLE if not to_check else PassStatus.SKIPPED if stop is not None
                     else PassStatus.FAILED if outcome.error is not None or outcome.failed_batches or (outcome.total and not outcome.calls)
                     else PassStatus.DONE)
    passes.append(AnalysisPass(
        id="critic", title="Семантическая проверка кандидатов (критик + арифметика)", method="llm+rules",
        status=critic_status, stage="critic", unit_name="кандидатов", units_total=outcome.total, units_checked=outcome.checked,
        notes=[*outcome.problems, *outcome.notes]
        + ([f"Подтверждённых дубликатов объединено с опубликованными замечаниями: {outcome.merged} (их цитаты перенесены)."]
           if outcome.merged else []), reason=(f"Остановлено: {outcome.error.code}" if outcome.error else
                                        f"Не выполнялся: обращения к модели остановлены ({stop.code})."
                                        if stop is not None and to_check else
                                        f"Не получен ответ критика по группам кандидатов: {outcome.failed_batches}."
                                        if outcome.failed_batches else
                                        "Кандидатов для проверки нет." if not to_check else None)))
    stop = stop or outcome.error
    # counted on the critic's own output: merging repeats later must not shrink the share of unchecked candidates
    unchecked_by_critic = sum(finding.semantic is None or finding.semantic.verdict is SemanticVerdict.NOT_CHECKED
                              for finding in to_check)

    published, refuted = [], []
    for finding in [*to_check, *mechanical]:
        verdict = finding.semantic.verdict
        if verdict in (SemanticVerdict.SUPPORTED, SemanticVerdict.REQUIRES_CLARIFICATION, SemanticVerdict.NOT_CHECKED):
            published.append(finding)
            continue
        finding.duplicate = verdict is SemanticVerdict.DUPLICATE
        reason = finding.semantic.reasoning or ""
        method = {"arithmetic": "арифметическая проверка", "llm_critic": "критик"}.get(finding.semantic.method, finding.semantic.method)
        target = (f" — объединён с замечанием {finding.semantic.duplicate_of}, его цитаты перенесены туда"
                  if finding.duplicate and finding.semantic.duplicate_of else "")
        finding.verification_notes.append(f"Семантическая проверка ({method}): {VERDICT_RU[verdict]}{target}. {reason}".strip())
        refuted.append(finding)
    for finding in published:
        assign_severity(finding)
    progress("Проверка повторов среди принятых замечаний…")
    consolidation = consolidate(client, document, published, stop_before=stop is not None, scope_checks=run.scope_checks)
    passes.append(consolidation.record)
    stop = stop or consolidation.error
    published = [finding for finding in published if not finding.duplicate]
    published, late_duplicates = deduplicate(published)
    if to_check and unchecked_by_critic / len(to_check) > MAX_NOT_CHECKED_SHARE:
        short_coverage(f"Семантическая проверка не выполнена для {unchecked_by_critic} из {len(to_check)} кандидатов "
                       f"(доля больше {MAX_NOT_CHECKED_SHARE:.0%}).")

    swept = sweep(published)  # a merge may have carried a removed part back into a narrowed item: checked once more
    for finding in published:  # stage 5К: evidence may have left a narrowed item — the type still needs two places
        settle_single_place(finding)
    if swept:
        consolidation.record.notes.append(f"Согласование сокращённых формулировок в конце анализа: изменено замечаний — "
                                          f"{swept} (поля, повторявшие убранную часть, убраны).")
    run.findings = order_and_number(document, published)
    run.rejected_findings = [*rejected, *duplicates, *refuted, *consolidation.merged, *late_duplicates]
    run.rejected_findings += hypotheses([*run.findings, *run.rejected_findings])
    for number, finding in enumerate(run.rejected_findings, start=1):
        finding.id = f"X-{number:03d}"
    _link_merged_duplicates(run)
    settle_statuses(run.reviews, run.set_assessments, run.findings)
    if settings.whole_document:  # stage 5Р: say why a criterion the per-requirement pass doubted has no finding
        for review in run.reviews:
            for assessment in review.assessments:
                if assessment.note and NO_PROOF_NOTE in assessment.note:
                    assessment.note = assessment.note.replace(NO_PROOF_NOTE, UNCONFIRMED_BY_READING_NOTE)
    settle_scope(run, consolidation.scope_links)

    for record in passes:
        if record.status in (PassStatus.FAILED, PassStatus.SKIPPED) and record.id != "critic":
            incomplete.append(f"Этап «{record.title}» не выполнен: {record.reason or 'причина не указана'}")
        elif record.id == "critic" and record.status in (PassStatus.FAILED, PassStatus.SKIPPED):
            incomplete.append(f"Семантическая проверка не выполнена: {record.reason or 'причина не указана'}")
    if stop is not None:
        incomplete.append(f"Обращения к модели остановлены: {stop.message} Полученные ответы сохранены в трассировке; "
                          "продолжить без повторных запросов можно с --trace-dir и --resume (итоговым такой отчёт не "
                          "станет: для сдачи нужен новый чистый прогон).")
    run.passes = passes
    run.llm_calls = client.records
    passport.model_versions = client.model_versions
    passport.resumed_calls = client.resumed_calls
    passport.incomplete_reasons = list(dict.fromkeys(incomplete))
    passport.coverage_reasons = list(dict.fromkeys(coverage))
    passport.status = "INCOMPLETE" if incomplete else "COMPLETED"
    passport.execution_status = ("STOPPED" if stop is not None else
                                 "FAILED" if any(record.status in (PassStatus.FAILED, PassStatus.SKIPPED) for record in passes)
                                 or extract_failure is not None else "COMPLETED")
    passport.usage = usage_summary(client, budget, provider, settings)
    finished = datetime.now().astimezone()
    passport.finished_at = finished.isoformat(timespec="seconds")
    passport.duration_s = round(time.monotonic() - clock, 1)
    humanize_references(run)  # [B033] → «строка 33», C26 → F-004 in report text; quotations are untouched
    run.summary = summarise(run)
    run.readiness = decide(run)
    confirmed = run.summary.defects_established + run.summary.defects_critic_supported
    progress(f"Готово: требований {run.summary.requirements_total}, дефектов с цитатами {run.summary.findings_total} "
             f"(подтверждено {confirmed}, не проверено {run.summary.defects_unverified}), "
             f"вопросов {run.summary.questions_total}, рекомендаций {run.summary.recommendations_total}, "
             f"отклонено кандидатов {run.summary.candidates_rejected}, объединено повторов {run.summary.candidates_merged}.")
    if client.trace_problems:  # the analysis is complete; only its audit record is not, which a release check will refuse
        progress(f"ВНИМАНИЕ: не записано файлов трассировки: {len(client.trace_problems)} ({'; '.join(client.trace_problems[:3])}). "
                 "Анализ выполнен, но такой прогон нельзя проверить по трассам и сдать как итоговый.")
    return run


HYPOTHESIS_NOTE = ("Гипотеза проверки, не опубликована: новое утверждение, которого нет в формулировке замечания "
                   "{source}, — проверка написала его, сокращая это замечание. Как часть замечания программа его не "
                   "приняла, отдельной семантической проверки оно не проходило; цитаты — те же, что у замечания {source}, "
                   "с них начинается проверка человеком.")


def hypotheses(findings: list[Finding]) -> list[Finding]:
    """Stage 5З: a new proposition a check wrote while restating a finding (`proposed_claims`) is never published as
    part of it. Each one is listed among the rejected candidates as an unverified hypothesis: its own entry, the source
    finding's verified quotations as the place to start, and no consequence, proposal or owner question of its own. It
    is not a candidate, a defect or a prediction (`Finding.hypothesis_of`; `summarise` counts it apart)."""
    entries = []
    for source in findings:
        for claim in source.proposed_claims:
            entries.append(source.model_copy(deep=True, update={
                "id": "", "candidate_id": "", "hypothesis_of": source.candidate_id or source.id,
                "title": f"Гипотеза проверки: {claim if len(claim) <= 120 else claim[:119].rstrip() + '…'}",
                "explanation": claim, "impact": None, "suggestion": None, "owner_question": None,
                "severity_basis": None, "original_wording": None, "merged": [], "unconfirmed_parts": [],
                "proposed_claims": [], "duplicate": False, "confidence": None,
                "evidence": [item.model_copy(deep=True) for item in source.evidence if item.verified],
                "semantic": SemanticCheck(verdict=SemanticVerdict.NOT_CHECKED, method="hypothesis"),
                "verification_notes": [HYPOTHESIS_NOTE.format(source=source.candidate_id or source.id)]}))
    return entries


def _link_merged_duplicates(run: AnalysisRun) -> None:
    """A candidate merged by the deterministic rule shares the fate of the item it was merged into: its note names that
    item and says whether it was published or rejected (never "published" when it was not)."""
    holders = {}
    for item in [*run.findings, *run.rejected_findings]:
        for merged in item.merged:
            holders.setdefault((merged.title, merged.found_by), item)
    published = {id(item) for item in run.findings}
    for finding in run.rejected_findings:
        if not finding.duplicate or (finding.semantic is not None and finding.semantic.verdict is SemanticVerdict.DUPLICATE):
            continue
        holder = holders.get((finding.title, finding.found_by))
        if holder is None or holder is finding:
            continue
        outcome = "опубликовано" if id(holder) in published else "отклонено, причина указана у него"
        finding.verification_notes.append(f"Объединён с {holder.id} ({outcome}).")
