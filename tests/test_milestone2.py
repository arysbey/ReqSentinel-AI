"""Milestone 2 regressions: semantic verification, deterministic candidates, readiness, budgets and isolation.

Each test states the old failure it guards against. Documents are synthetic and unrelated to the organisers'
materials; the scripted model answers stand in for an LLM and never reach the network.
"""
from __future__ import annotations

import re

import httpx
import pytest

from reqsentinel import errors
from reqsentinel.cli import main
from reqsentinel.config import Settings, load_settings
from reqsentinel.ingest import load_document
from reqsentinel.llm.base import Budget
from reqsentinel.llm.gemini import GeminiProvider
from reqsentinel.llm.mock import MockProvider
from reqsentinel.models import (
    BlockKind,
    Category,
    PassStatus,
    Readiness,
    RunMode,
    SemanticVerdict,
    Severity,
    Verification,
)
from reqsentinel.pipeline.decide import coverage_gaps
from reqsentinel.pipeline.run import analyse
from reqsentinel.report.markdown import render_markdown
from reqsentinel.rubric import SET_IDS

from .conftest import (
    ALL_ASPECTS,
    ALL_DIMENSIONS,
    FIXTURES,
    PASS_ALL,
    cashback_answers,
    critic_candidates,
    supporting_critic,
)

CASHBACK = FIXTURES / "loyalty_cashback.md"
# Stage E: "full impact" includes the consequence reaching the core business flow (required for critical).
FULL = {"conflicting_obligations": True, "blocks_implementation": True, "blocks_testing": True, "customer_or_money_impact": True,
        "core_business_flow": True}


# --------------------------------------------------------------------------- scripted model for ad-hoc documents


def scripted(document, kinds: dict[str, str] | None = None, set_answers: dict | None = None, critic=None, seen: dict | None = None):
    """Every content block becomes one requirement; reviews pass; set passes answer from `set_answers`."""
    kinds = kinds or {}

    def handler(stage, system, prompt):
        if seen is not None:
            seen.setdefault(stage, prompt)
        if stage == "extract":
            requirements = [{"block_ids": [block.id], "original_id": _label(block.text), "kind": kinds.get(block.id, "functional"),
                             "statement": block.text[:120]} for block in document.blocks
                            if block.kind not in (BlockKind.HEADING, BlockKind.TABLE_HEADER) and not block.is_blank]
            return {"requirements": requirements, "other_blocks": []}
        if stage.startswith("review_"):
            batch = prompt.split("individually: ", 1)[1].split(".", 1)[0].split(", ")
            return {"reviews": [{"requirement_id": req_id, "statuses": dict(PASS_ALL)} for req_id in batch], "findings": []}
        if stage.startswith("critic_"):
            return critic(prompt) if critic else supporting_critic(prompt)
        answers = {
            "set_acceptance": {"checks": [], "findings": []},
            "set_logic": {"pairs": [], "dimensions": [dict(item) for item in ALL_DIMENSIONS], "findings": []},
            "set_logic_followup": {"pairs": [], "dimensions": [], "findings": []},
            "consolidate": {"groups": []},
            "set_interface": {"aspects": [dict(item) for item in ALL_ASPECTS], "findings": []},
            "set_review": {"assessments": [{"criterion": name, "status": "PASS", "note": "—"} for name in SET_IDS],
                           "findings": []},
        }
        answer = answers[stage]
        answer.update((set_answers or {}).get(stage, {}))
        return answer

    return handler


def _label(text: str) -> str | None:
    found = re.match(r"^\W*([A-Z]{2}-\d+)\b", text)
    return found.group(1) if found else None


def _settings(**changes) -> Settings:
    values = dict(api_key="test-key-not-real", min_interval_s=0, max_retries=2, review_batch_size=4, fallback_models=[])
    values.update(changes)
    return Settings(**values)


def _block_with(document, text: str) -> str:
    return next(block.id for block in document.blocks if text in block.text)


def _set_finding(title, criterion, type_, evidence, explanation="Пояснение.", **extra) -> dict:
    return {"criterion": criterion, "type": type_, "severity": "critical", "title": title, "explanation": explanation,
            "requirement_ids": [], "evidence": [{"block_id": block, "quote": quote} for block, quote in evidence],
            "inspected_scope": None, "impact": "Последствие.", "suggestion": "Исправить.", "owner_question": None,
            "confidence": 0.9, **extra}


# --------------------------------------------------------------------------- 1. arithmetic: no false contradiction


def test_consistent_worked_example_is_not_published_as_a_contradiction():
    """Old behaviour: a quote check alone accepted «1 %» vs «10 000 ₸ → 100 ₸» as a verified critical contradiction."""
    def handler(stage, system, prompt):
        answer = cashback_answers(stage, system, prompt)
        if stage == "set_review":
            answer["findings"] = [_set_finding(
                "Процент кэшбэка противоречит примеру", "set_consistent", "contradiction",
                [("B006", "Кэшбэк начисляется в размере 1 % от суммы каждой покупки"), ("B014", "Начислено 100 ₸ кэшбэка")],
                explanation="В правиле 1 %, а в примере 100 ₸.")]
        return answer

    run = analyse(CASHBACK, _settings(), MockProvider(handler))
    refuted = next(finding for finding in run.rejected_findings if finding.title == "Процент кэшбэка противоречит примеру")
    assert refuted.verification is Verification.VERIFIED  # both citations are real: the anchor check alone would publish it
    assert refuted.semantic.verdict is SemanticVerdict.CONTRADICTED_BY_SOURCE and refuted.semantic.method == "arithmetic"
    assert "10 000 × 1 % = 100" in refuted.semantic.reasoning
    assert all(finding.title != refuted.title for finding in run.findings)
    assert "Процент кэшбэка противоречит примеру" not in render_markdown(run).split("## Приложение Г")[0]


def test_inconsistent_worked_example_reaches_the_critic(tmp_path):
    path = tmp_path / "fees.md"
    path.write_text("# Переводы\n\n* **TR-1.** Комиссия за перевод — 2 % от суммы перевода.\n\n"
                    "Пример: перевод на 5 000 ₽ — комиссия за перевод 150 ₽.\n", encoding="utf-8")
    document = load_document(path)
    seen: dict = {}
    run = analyse(path, _settings(), MockProvider(scripted(document, seen=seen)))
    assert "Пример расчёта не согласуется со ставкой" in seen["critic_01"]  # a heuristic rule is never self-confirming
    published = [finding for finding in run.findings if finding.rule_id == "arith.percent_example"]
    assert len(published) == 1 and published[0].semantic.method == "llm_critic"


# --------------------------------------------------------------------------- 2. "missing" information stated elsewhere

OTP = ("# Платежи\n\n## Подтверждение\n\n* **PM-1.** Платёж подтверждается одноразовым кодом из SMS.\n\n"
       "## Безопасность\n\n* **PM-2.** Одноразовый код действует 3 минуты, после чего отклоняется.\n")


def _otp_run(tmp_path, counter_quote: str):
    path = tmp_path / "otp.md"
    path.write_text(OTP, encoding="utf-8")
    document = load_document(path)
    first, second = _block_with(document, "PM-1"), _block_with(document, "PM-2")
    omission = _set_finding("Не задан срок действия одноразового кода", "set_complete", "omission",
                            [(first, "Платёж подтверждается одноразовым кодом из SMS")],
                            explanation="Нет срока действия одноразового кода.", inspected_scope="Раздел «Подтверждение».")

    def critic(prompt):
        (candidate_id, _), = critic_candidates(prompt)
        return {"verdicts": [{"candidate_id": candidate_id, "verdict": "CONTRADICTED_BY_SOURCE", "category": "defect",
                              "reasoning": "Срок указан в разделе «Безопасность».",
                              # impact is given: a critic that gives none leaves the candidate NOT_CHECKED (test_audit_fixes.py)
                              "impact": {"blocks_implementation": True},
                              "counter_evidence": [{"block_id": second, "quote": counter_quote}]}]}

    seen: dict = {}
    run = analyse(path, _settings(), MockProvider(scripted(document, set_answers={"set_review": {"findings": [omission]}},
                                                           critic=critic, seen=seen)))
    return run, seen, second


def test_omission_refuted_by_text_elsewhere_is_rejected_with_counter_evidence(tmp_path):
    """Old behaviour: an omission whose quote existed was published even though another section held the answer."""
    run, seen, second = _otp_run(tmp_path, "Одноразовый код действует 3 минуты")
    possibly = next(line for line in seen["critic_01"].splitlines() if line.startswith("possibly_related:"))
    assert f"[{second}]" in possibly  # retrieval shows the critic where the answer may be
    refuted = next(finding for finding in run.rejected_findings if finding.title.startswith("Не задан срок"))
    assert refuted.semantic.verdict is SemanticVerdict.CONTRADICTED_BY_SOURCE
    assert refuted.semantic.counter_evidence[0].verified and refuted.semantic.counter_evidence[0].span.block_id == second
    assert run.findings == [] and run.readiness.verdict is Readiness.READY


def test_unproven_objection_of_the_critic_becomes_a_question_not_a_rejection(tmp_path):
    run, _, _ = _otp_run(tmp_path, "Одноразовый код действует 10 минут")  # the critic's counter-quote does not exist
    (finding,) = run.findings
    assert finding.category is Category.QUESTION and finding.semantic.verdict is SemanticVerdict.REQUIRES_CLARIFICATION
    assert run.summary.findings_total == 0 and run.summary.questions_total == 1
    assert run.readiness.verdict is Readiness.READY_WITH_CONDITIONS


# --------------------------------------------------------------------------- 3. incompatible state transitions


def test_transition_out_of_a_final_state_is_found_even_when_the_model_misses_it(tmp_path):
    """Old behaviour: only the model could notice it; with silent model passes nothing was reported."""
    path = tmp_path / "orders.md"
    path.write_text("# Заказы\n\n* **OR-1.** CLOSED — конечный статус заказа.\n* **OR-2.** Оператор переводит заказ из "
                    "статуса CLOSED в ACTIVE по запросу клиента.\n", encoding="utf-8")
    document = load_document(path)
    critic = lambda prompt: supporting_critic(prompt, {title: {"impact": {"conflicting_obligations": True,  # noqa: E731
                                                                          "blocks_implementation": True}}
                                                       for _, title in critic_candidates(prompt)})
    run = analyse(path, _settings(), MockProvider(scripted(document, critic=critic)))
    (finding,) = [finding for finding in run.findings if finding.rule_id == "state.transition_conflict"]
    assert finding.category is Category.DEFECT and finding.severity is Severity.MAJOR and len(finding.verified_spans) == 2
    assert {span.location for span in finding.verified_spans} == {"строка 3", "строка 4"}


# --------------------------------------------------------------------------- 4. acceptance criteria vs temporal rules

BONUS = ("# Бонусы\n\n## Правила\n\n* **BN-1.** Бонусные баллы за месяц начисляются в первый рабочий день следующего месяца.\n"
         "* **BN-2.** За каждые 1 000 ₸ покупок начисляется 50 бонусных баллов.\n\n## Критерии приёмки\n\n"
         "| № | Сценарий | Ожидаемый результат |\n| --- | --- | --- |\n"
         "| AC-1 | Покупка на 2 000 ₸ 10 марта | 100 бонусных баллов начислены 10 марта |\n")


def test_acceptance_criterion_is_paired_with_the_temporal_rule_it_must_follow(tmp_path):
    """Old behaviour: one generic set prompt; nothing told the model which rule an acceptance row must agree with."""
    path = tmp_path / "bonus.md"
    path.write_text(BONUS, encoding="utf-8")
    document = load_document(path)
    rule, row = _block_with(document, "BN-1"), _block_with(document, "AC-1")
    conflict = _set_finding("Критерий приёмки ожидает начисление в день покупки", "set_consistent", "contradiction",
                            [(row, "100 бонусных баллов начислены 10 марта"),
                             (rule, "начисляются в первый рабочий день следующего месяца")])
    seen: dict = {}
    critic = lambda prompt: supporting_critic(prompt, {title: {"impact": FULL} for _, title in critic_candidates(prompt)})  # noqa: E731
    run = analyse(path, _settings(), MockProvider(scripted(
        document, kinds={row: "acceptance_criterion"}, set_answers={"set_acceptance": {"findings": [conflict]}},
        critic=critic, seen=seen)))
    hint = next(line for line in seen["set_acceptance"].splitlines() if "AC-1" in line and "связанные требования" in line)
    assert "BN-1" in hint  # the pairing is computed by code before the model is asked
    assert f"[{rule}]" in seen["set_acceptance"] and "следующего месяца" in seen["set_acceptance"]  # the temporal fact
    (finding,) = run.findings
    assert finding.found_by == "set_acceptance" and finding.severity is Severity.CRITICAL
    assert {span.block_id for span in finding.verified_spans} == {rule, row}
    acceptance = next(record for record in run.passes if record.id == "set_acceptance")
    assert acceptance.status is PassStatus.DONE and acceptance.units_total == 1


# --------------------------------------------------------------------------- 5. weak evidence cannot be critical


def _cashback_with(critic_verdicts: dict | None = None, contradiction: dict | None = None, critic=None):
    def handler(stage, system, prompt):
        answer = cashback_answers(stage, system, prompt)
        if stage == "set_review" and contradiction:
            answer["findings"][0].update(contradiction)
        if stage.startswith("critic_"):
            if critic:
                return critic(prompt)
            return supporting_critic(prompt, critic_verdicts)
        return answer
    return MockProvider(handler)


LIMIT = "Лимит кэшбэка задан и отменён"


@pytest.mark.parametrize("case", ["question", "low_confidence", "partial_evidence", "critic_failed"])
def test_uncertain_support_never_yields_a_critical_defect(case):
    changes = {
        "question": dict(critic_verdicts={LIMIT: {"verdict": "REQUIRES_CLARIFICATION", "impact": FULL}}),
        "low_confidence": dict(critic_verdicts={LIMIT: {"impact": FULL}}, contradiction={"confidence": 0.3}),
        "partial_evidence": dict(critic_verdicts={LIMIT: {"impact": FULL}}, contradiction={"evidence": [
            {"block_id": "B008", "quote": "Максимальный кэшбэк за календарный месяц составляет 5 000 ₸"},
            {"block_id": "B009", "quote": "Кэшбэк за месяц не ограничен"},
            {"block_id": "B009", "quote": "Кэшбэк за месяц ограничен 10 000 ₸"}]}),  # one fabricated citation
        "critic_failed": dict(critic=lambda prompt: {"verdicts": "not a list"}),  # schema failure twice
    }[case]
    run = analyse(CASHBACK, _settings(), _cashback_with(**changes))
    finding = next(finding for finding in run.findings if finding.title == LIMIT)
    assert finding.severity is not Severity.CRITICAL
    assert run.summary.critical_finding_ids == [] and run.readiness.verdict is not Readiness.NOT_READY
    if case == "critic_failed":
        assert finding.semantic.verdict is SemanticVerdict.NOT_CHECKED
        assert run.readiness.verdict is Readiness.INCOMPLETE  # most candidates unchecked: no readiness claim at all
    else:
        assert "Не критичная, потому что" in finding.severity_basis


def test_supported_fully_cited_money_conflict_is_critical():
    run = analyse(CASHBACK, _settings(), _cashback_with(critic_verdicts={LIMIT: {"impact": FULL}}))
    finding = next(finding for finding in run.findings if finding.title == LIMIT)
    assert finding.severity is Severity.CRITICAL and run.readiness.verdict is Readiness.NOT_READY


def test_recommendation_is_not_a_defect_and_does_not_block():
    run = analyse(CASHBACK, _settings(), _cashback_with(critic_verdicts={
        title: {"category": "recommendation"} for title in (LIMIT, "Не описан возврат покупки", "Срок начисления не измерим",
                                                            "«Удобный» не проверяется")}))
    assert run.summary.findings_total == 0 and run.summary.recommendations_total == 4
    assert {finding.severity for finding in run.findings} == {Severity.INFO}
    # recommendations add no condition; the only remaining reason is the fixture's anchor-rejected model claims, followed
    # by the coverage gaps of the scripted set passes, which are always disclosed
    gaps = coverage_gaps(run)
    assert run.readiness.verdict is Readiness.READY_WITH_CONDITIONS and run.readiness.reasons[1:] == gaps
    assert "без подтверждения" in run.readiness.reasons[0] and run.readiness.fix_first == []
    assert "## Приложение В. Рекомендации" in render_markdown(run)


def test_critic_duplicate_and_insufficient_verdicts_are_rejected_with_reasons():
    run = analyse(CASHBACK, _settings(), _cashback_with(critic=lambda prompt: supporting_critic(prompt, {
        "Не описан возврат покупки": {"verdict": "INSUFFICIENT_EVIDENCE", "reasoning": "Цитата не говорит о возвратах."},
        "Срок начисления не измерим": {"verdict": "DUPLICATE", "duplicate_of": dict(
            (title, cid) for cid, title in critic_candidates(prompt))[LIMIT]},
        "«Удобный» не проверяется": {"verdict": "DUPLICATE", "duplicate_of": "C99"},  # unknown target: not trusted
    })))
    rejected = {finding.title: finding for finding in run.rejected_findings}
    assert rejected["Не описан возврат покупки"].semantic.verdict is SemanticVerdict.INSUFFICIENT_EVIDENCE
    # Changed on purpose: "Срок…" cites B007 and its claimed original "Лимит…" cites B008/B009, so they share no block and
    # the duplicate claim is not accepted; the candidate stays published, unchecked. A duplicate that DOES share a block is
    # still removed (test_audit_fixes.py::test_valid_duplicate_is_still_removed).
    unconfirmed = next(finding for finding in run.findings if finding.title == "Срок начисления не измерим")
    assert unconfirmed.semantic.verdict is SemanticVerdict.NOT_CHECKED and not unconfirmed.duplicate
    assert "дубликат не принят" in unconfirmed.semantic.reasoning
    unknown = next(finding for finding in run.findings if finding.title == "«Удобный» не проверяется")
    assert unknown.semantic.verdict is SemanticVerdict.NOT_CHECKED


# --------------------------------------------------------------------------- 6. budgets, retries and fallback


def _gemini(responses, settings):
    requests = []

    def handler(request):
        requests.append(request)
        return responses[min(len(requests) - 1, len(responses) - 1)]

    return GeminiProvider(settings, transport=httpx.MockTransport(handler), sleep=lambda _: None), requests


def test_retries_and_fallback_cannot_exceed_the_attempt_budget():
    """Old behaviour: the budget was checked once per stage, so retries and fallbacks could send more requests."""
    settings = _settings(max_retries=4, fallback_models=["backup-model"])
    provider, requests = _gemini([httpx.Response(503, json={"error": {"message": "busy"}})], settings)
    budget = Budget(max_requests=3, max_total_tokens=0)
    with pytest.raises(errors.BudgetExceeded):
        provider.generate(stage="s", system="sys", prompt="p", schema={}, budget=budget)
    assert len(requests) == 3 and budget.requests == 3 and budget.failed_attempts == 3 and budget.exhausted


def test_token_budget_is_checked_before_the_request_is_sent():
    provider, requests = _gemini([httpx.Response(200, json={})], _settings())
    with pytest.raises(errors.BudgetExceeded):
        provider.generate(stage="s", system="sys", prompt="x" * 3000, schema={}, budget=Budget(10, 100))
    assert requests == []


def test_failed_attempts_are_charged_and_reported_per_call():
    settings = _settings(max_retries=1)
    ok = httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": '{"requirements": [], "other_blocks": []}'}]},
                                                   "finishReason": "STOP"}],
                                   "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5, "totalTokenCount": 15}})
    provider, requests = _gemini([httpx.Response(503, json={"error": {"message": "busy"}}), ok], settings)
    run = analyse(CASHBACK, settings, provider)
    usage = run.passport.usage
    assert usage.fresh_attempts == 2 and usage.fresh_failed_attempts == 1 and usage.fresh_total_tokens == 15
    assert run.llm_calls[0].attempts == 2 and run.llm_calls[0].failed_attempts == 1
    assert run.readiness.verdict is Readiness.INCOMPLETE  # nothing extracted: no claim


# --------------------------------------------------------------------------- 7. graceful stop on quota / budget


def test_quota_exhaustion_mid_run_keeps_partial_results_and_marks_the_run_incomplete():
    def handler(stage, system, prompt):
        if stage == "review_02":
            raise errors.LLMQuotaError("Дневная квота исчерпана.", "Продолжите завтра с --resume.")
        return cashback_answers(stage, system, prompt)

    run = analyse(CASHBACK, _settings(), MockProvider(handler))
    statuses = {record.id: record.status for record in run.passes}
    assert statuses["review_each"] is PassStatus.FAILED and statuses["set_review"] is PassStatus.SKIPPED
    assert statuses["critic"] is PassStatus.SKIPPED and statuses["rules"] is PassStatus.DONE
    assert run.readiness.verdict is Readiness.INCOMPLETE and any("--resume" in reason for reason in run.readiness.reasons)
    kept = next(finding for finding in run.findings if finding.title == "Срок начисления не измерим")
    assert kept.semantic.verdict is SemanticVerdict.NOT_CHECKED and kept.severity is not Severity.CRITICAL
    assert "АНАЛИЗ НЕ ЗАВЕРШЁН" in render_markdown(run)


def test_request_budget_stops_the_pipeline_without_crashing():
    run = analyse(CASHBACK, _settings(max_requests=3), MockProvider(cashback_answers))
    assert sum(record.attempts for record in run.llm_calls) <= 3 and run.passport.usage.budget_exhausted
    assert run.passport.status == "INCOMPLETE" and any("бюджет попыток" in reason for reason in run.passport.incomplete_reasons)


# --------------------------------------------------------------------------- 8. isolation: no key, no .env, no network


def test_clean_checkout_without_a_key_makes_zero_model_calls(tmp_path, monkeypatch, capsys):
    """Old behaviour: tests and checks could pick up a developer's `.env` from the working directory."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("GEMINI_API_KEY=must-not-be-loaded-in-tests\n", encoding="utf-8")
    attempts = []
    monkeypatch.setattr(GeminiProvider, "_generate_with", lambda self, *args, **kwargs: attempts.append(args))
    code = main(["review", "--input", str(CASHBACK), "--output", str(tmp_path / "report.md")])
    assert code == errors.EXIT_CONFIG and attempts == [] and not (tmp_path / "report.md").exists()
    assert "GEMINI_API_KEY" in capsys.readouterr().err
    assert load_settings().api_key == ""  # the implicit .env lookup is disabled for tests
    assert load_settings(tmp_path / ".env").api_key == "must-not-be-loaded-in-tests"  # an explicit file is still honoured


def test_unit_tests_cannot_open_network_connections():
    with pytest.raises(AssertionError, match="network"):
        httpx.Client().get("https://example.invalid/")


# --------------------------------------------------------------------------- 9. extraction: fragments and coverage


def test_one_block_can_hold_several_atomic_requirements_and_uncovered_obligations_are_reported(tmp_path):
    path = tmp_path / "atm.md"
    path.write_text("# Банкомат\n\nБанкомат должен выдавать чек. Банкомат должен блокировать карту после трёх ошибок PIN. "
                    "Сервис должен вести журнал операций.\n", encoding="utf-8")
    document = load_document(path)
    block = _block_with(document, "чек")

    def handler(stage, system, prompt):
        if stage == "extract":
            return {"requirements": [
                {"block_ids": [block], "original_id": None, "kind": "functional", "statement": "Выдать чек.",
                 "fragment": "Банкомат должен выдавать чек"},
                {"block_ids": [block], "original_id": None, "kind": "functional", "statement": "Блокировать карту.",
                 "fragment": "блокировать карту после трёх ошибок PIN"},
                {"block_ids": [block], "original_id": None, "kind": "functional", "statement": "Повтор.",
                 "fragment": "должен выдавать чек"},  # overlaps the first fragment: dropped
            ], "other_blocks": []}
        return scripted(document)(stage, system, prompt)

    run = analyse(path, _settings(), MockProvider(handler))
    assert [requirement.spans[0].quote for requirement in run.requirements] == [
        "Банкомат должен выдавать чек.", "Банкомат должен блокировать карту после трёх ошибок PIN."]
    assert [span.quote for span in run.uncovered_normative] == ["Сервис должен вести журнал операций."]
    assert "Сервис должен вести журнал операций" in render_markdown(run)


# --------------------------------------------------------------------------- 10. report and accounting


def test_report_separates_defects_questions_recommendations_and_rejections():
    run = analyse(CASHBACK, _settings(), _cashback_with(critic_verdicts={
        "Не описан возврат покупки": {"verdict": "REQUIRES_CLARIFICATION", "owner_question": {
            "question": "Что происходит с кэшбэком при возврате покупки?", "options": ["Списывается", "Остаётся"],
            "acceptance_scenario": None}},
        "«Удобный» не проверяется": {"category": "recommendation"}}))
    report = render_markdown(run)
    # Appendix A was renamed in Milestone 3A: it also lists defects without a semantic verdict, which are not "confirmed".
    for heading in ("## Приложение А. Дефекты с подтверждёнными цитатами", "## Приложение Б. Очередь решений для владельца требований",
                    "## Приложение В. Рекомендации", "## Приложение Г. Отклонённые кандидаты и объединённые повторы",
                    "## Приложение Д. Покрытие анализа и ограничения", "## Приложение Е. Методика"):
        assert heading in report
    assert "Что происходит с кэшбэком при возврате покупки?" in report
    assert (run.summary.findings_total, run.summary.questions_total, run.summary.recommendations_total) == (2, 1, 1)
    assert "Ответы заглушки (MOCK)" in report and "Семантическая проверка кандидатов" in report


def test_live_usage_separates_fresh_and_resumed_answers(tmp_path):
    live = MockProvider(cashback_answers)
    live.mode = RunMode.LIVE
    first = analyse(CASHBACK, _settings(), live, trace_dir=tmp_path)
    assert first.passport.usage.fresh_attempts == len(first.llm_calls) and first.passport.usage.resumed_calls == 0
    again = analyse(CASHBACK, _settings(), live, trace_dir=tmp_path, resume=True)
    assert again.passport.usage.fresh_attempts == 0 and again.passport.usage.resumed_calls == len(first.llm_calls)
    assert {group.stage_group for group in again.passport.usage.by_stage} >= {"extract", "review", "set_review", "critic"}
