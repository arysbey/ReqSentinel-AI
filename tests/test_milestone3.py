"""Milestone 3A engine changes: soft token cap with an answer allowance, user cancellation, and the assurance of
published items (established by a rule / supported by the critic / unverified / rejected). No model is called."""
from __future__ import annotations

import httpx
import pytest

from reqsentinel import errors
from reqsentinel.llm.budget import AttemptLog, Budget
from reqsentinel.llm.mock import MockProvider
from reqsentinel.models import (
    Assurance,
    Category,
    Evidence,
    Finding,
    FindingType,
    Readiness,
    Scope,
    SemanticCheck,
    SemanticVerdict,
    Severity,
    SourceSpan,
    Verification,
)
from reqsentinel.pipeline.decide import decide, summarise
from reqsentinel.pipeline.run import analyse
from reqsentinel.report.markdown import render_markdown

from .conftest import FIXTURES, cashback_answers
from .test_milestone2 import _cashback_with, _gemini, _settings

CASHBACK = FIXTURES / "loyalty_cashback.md"
OK = {"candidates": [{"content": {"parts": [{"text": "{}"}]}, "finishReason": "STOP"}],
      "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5, "totalTokenCount": 15}}


# --------------------------------------------------------------------------- token budget


def test_the_answer_allowance_is_reserved_before_the_request_is_sent():
    """Old behaviour: only the prompt estimate was reserved, so a long answer could pass the token cap unnoticed."""
    prompt = "x" * 1500  # ≈ 501 tokens by the 3-characters-per-token estimate
    provider, requests = _gemini([httpx.Response(200, json=OK)], _settings(max_output_tokens=600))
    with pytest.raises(errors.BudgetExceeded, match="резерв на ответ 600"):
        provider.generate(stage="s", system="", prompt=prompt, schema={}, budget=Budget(10, 1000))
    assert requests == []  # refused before anything was sent

    provider, requests = _gemini([httpx.Response(200, json=OK)], _settings(max_output_tokens=200))
    budget = Budget(10, 1000)
    provider.generate(stage="s", system="", prompt=prompt, schema={}, budget=budget)
    assert len(requests) == 1 and budget.observed_tokens == 15


def test_a_token_overrun_is_recorded_and_no_further_attempt_is_sent():
    budget = Budget(max_requests=10, max_total_tokens=1000)
    budget.reserve("first", 100, 100)
    budget.record(AttemptLog("first", "m", "ok", 1.0, 900, 100, 300, 1300))  # the service used more than reserved
    assert budget.token_overrun == 300
    with pytest.raises(errors.BudgetExceeded):
        budget.reserve("second", 1, 0)


def test_the_attempt_cap_is_hard_even_without_a_token_cap():
    budget = Budget(max_requests=2, max_total_tokens=0)
    for stage in ("a", "b"):
        budget.reserve(stage)
        budget.record(AttemptLog(stage, "m", "ok", 0.0, 1, 1, None, 2))
    with pytest.raises(errors.BudgetExceeded, match="бюджет попыток"):
        budget.reserve("c")


def test_the_report_calls_the_token_cap_soft_and_the_attempt_cap_hard():
    run = analyse(CASHBACK, _settings(), MockProvider(cashback_answers))
    passport = render_markdown(run).split("## 2.", 1)[0]
    assert "жёсткий лимит" in passport and "мягкий лимит" in passport
    assert run.passport.usage.token_overrun == 0


# --------------------------------------------------------------------------- cancellation


def test_cancelling_stops_at_the_next_request_and_keeps_what_was_obtained():
    calls: list[str] = []
    state = {"cancel": None}

    def handler(stage, system, prompt):
        calls.append(stage)
        if stage == "extract":
            state["cancel"] = "кнопка «Остановить» в интерфейсе"
        return cashback_answers(stage, system, prompt)

    run = analyse(CASHBACK, _settings(), MockProvider(handler), cancel_check=lambda: state["cancel"])
    assert calls == ["extract"]  # no request after the cancel flag was raised
    assert run.requirements and run.readiness.verdict is Readiness.INCOMPLETE
    assert run.passport.usage.cancelled == "кнопка «Остановить» в интерфейсе"
    assert "остановлен пользователем" in render_markdown(run)


# --------------------------------------------------------------------------- assurance of published items


def _finding(semantic: SemanticCheck | None, category=Category.DEFECT, verification=Verification.VERIFIED,
             severity=Severity.MAJOR, **extra) -> Finding:
    span = SourceSpan(block_id="B001", quote="Текст требования.", location="строка 1", line_start=1, line_end=1)
    return Finding(scope=Scope.REQUIREMENT, criterion="unambiguous", type=FindingType.AMBIGUITY, severity=severity,
                   title="Пример", explanation="Пояснение.", evidence=[Evidence(block_id="B001", claimed_quote=span.quote,
                                                                              verified=True, span=span)],
                   verification=verification, category=category, semantic=semantic, **extra)


@pytest.mark.parametrize(("semantic", "verification", "expected"), [
    (SemanticCheck(verdict=SemanticVerdict.SUPPORTED, method="rule"), Verification.VERIFIED, Assurance.ESTABLISHED_BY_RULE),
    (SemanticCheck(verdict=SemanticVerdict.SUPPORTED, method="llm_critic"), Verification.VERIFIED, Assurance.CRITIC_SUPPORTED),
    (SemanticCheck(verdict=SemanticVerdict.REQUIRES_CLARIFICATION, method="llm_critic"), Verification.VERIFIED,
     Assurance.CRITIC_SUPPORTED),
    (SemanticCheck(verdict=SemanticVerdict.NOT_CHECKED, method="not_run"), Verification.VERIFIED, Assurance.UNVERIFIED),
    (None, Verification.VERIFIED, Assurance.UNVERIFIED),  # a run made before the semantic check existed
    (SemanticCheck(verdict=SemanticVerdict.CONTRADICTED_BY_SOURCE, method="arithmetic"), Verification.VERIFIED,
     Assurance.REJECTED),
    (SemanticCheck(verdict=SemanticVerdict.SUPPORTED, method="llm_critic"), Verification.REJECTED, Assurance.REJECTED),
])
def test_assurance_of_a_finding(semantic, verification, expected):
    finding = _finding(semantic, verification=verification)
    assert finding.assurance is expected
    assert finding.model_dump(mode="json")["assurance"] == expected.value  # the UI and every export read the same value
    assert Finding.model_validate(finding.model_dump(mode="json")).assurance is expected  # loads back without errors


def test_an_unverified_defect_is_never_counted_or_worded_as_confirmed():
    def critic_without_verdicts(stage, system, prompt):
        if stage.startswith("critic_"):
            return {"verdicts": []}  # the critic answered but judged nothing: every candidate stays NOT_CHECKED
        return cashback_answers(stage, system, prompt)

    run = analyse(CASHBACK, _settings(), MockProvider(critic_without_verdicts))
    defects = [finding for finding in run.findings if finding.category is Category.DEFECT]
    llm_defects = [finding for finding in defects if finding.rule_id is None]
    assert llm_defects and all(finding.assurance is Assurance.UNVERIFIED for finding in llm_defects)
    summary = run.summary
    assert summary.defects_unverified == len(llm_defects) + sum(
        finding.assurance is Assurance.UNVERIFIED for finding in defects if finding.rule_id)
    assert summary.defects_established + summary.defects_critic_supported + summary.defects_unverified == summary.findings_total
    assert all(finding.severity is not Severity.CRITICAL for finding in llm_defects)
    assert run.readiness.verdict is not Readiness.READY
    report = render_markdown(run)
    assert f"не проверено семантически {summary.defects_unverified}" in report
    assert "не проверено семантически — кандидат" in report  # the card says so for each unverified defect
    assert not any("подтверждено существенных" in reason for reason in run.readiness.reasons
                   if summary.defects_established + summary.defects_critic_supported == 0)


def test_historical_findings_without_a_semantic_check_are_unverified_in_counts_and_readiness():
    run = analyse(CASHBACK, _settings(), _cashback_with())
    for finding in run.findings:
        finding.semantic = None  # how a Milestone 1 run looks when loaded today
    run.summary = summarise(run)
    decision = decide(run)
    assert run.summary.defects_unverified == run.summary.findings_total > 0
    assert run.summary.defects_established == run.summary.defects_critic_supported == 0
    assert any("без семантической проверки" in reason for reason in decision.reasons)
    assert not any(reason.startswith("Подтверждено") or "подтверждено существенных" in reason for reason in decision.reasons)
