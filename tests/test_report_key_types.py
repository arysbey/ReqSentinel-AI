"""The "key defect type" table of the report (ТЗ §6: непроверяемые, противоречивые, неполные формулировки).

The table is computed from the published defects only: questions to the owner and recommendations are not defects
and must not be counted there, and every defect type of the three groups must land in its own row.
"""
from __future__ import annotations

from reqsentinel.config import Settings
from reqsentinel.llm.mock import MockProvider
from reqsentinel.models import Category, Finding, FindingType, Scope, Severity
from reqsentinel.pipeline.decide import decide, summarise
from reqsentinel.pipeline.run import analyse
from reqsentinel.report.markdown import KEY_TYPES, render_markdown

from .conftest import FIXTURES, cashback_answers


def _finding(number: int, kind: FindingType, category: Category = Category.DEFECT) -> Finding:
    return Finding(id=f"F-{number:03d}", scope=Scope.REQUIREMENT, criterion="verifiable", type=kind,
                   severity=Severity.MINOR, category=category, title=f"Замечание {number}", explanation="—")


def _row(report: str, label: str) -> str:
    return next(line for line in report.splitlines() if line.startswith(f"| {label} |"))


def _without_findings(run):
    """The scripted run with its findings removed, so the test controls every published finding."""
    for review in run.reviews:
        for assessment in review.assessments:
            assessment.finding_ids = []
    for assessment in run.set_assessments:
        assessment.finding_ids = []
    run.rejected_findings = []
    return run


def test_each_defect_type_lands_in_its_row_and_questions_are_not_counted():
    settings = Settings(api_key="test-key-not-real", min_interval_s=0, max_retries=2, review_batch_size=4, fallback_models=[])
    run = _without_findings(analyse(FIXTURES / "loyalty_cashback.md", settings, MockProvider(cashback_answers)))
    run.findings = [
        _finding(1, FindingType.UNVERIFIABLE), _finding(2, FindingType.CONTRADICTION), _finding(3, FindingType.INCONSISTENCY),
        _finding(4, FindingType.INCOMPLETE), _finding(5, FindingType.OMISSION), _finding(6, FindingType.TRACEABILITY_GAP),
        _finding(7, FindingType.AMBIGUITY),  # a defect outside the three key groups
        _finding(8, FindingType.CONTRADICTION, Category.QUESTION),  # a question, not a defect
        _finding(9, FindingType.UNVERIFIABLE, Category.RECOMMENDATION),
    ]
    run.summary = summarise(run)
    run.readiness = decide(run)
    report = render_markdown(run)
    assert [label for label, _ in KEY_TYPES] == ["Непроверяемые формулировки", "Противоречивые формулировки",
                                                 "Неполные формулировки и пропуски"]
    assert _row(report, "Непроверяемые формулировки") == "| Непроверяемые формулировки | 1 | F-001 |"
    assert _row(report, "Противоречивые формулировки") == "| Противоречивые формулировки | 2 | F-002, F-003 |"
    assert _row(report, "Неполные формулировки и пропуски") == "| Неполные формулировки и пропуски | 3 | F-004, F-005, F-006 |"


def test_an_empty_group_shows_zero_and_a_dash():
    settings = Settings(api_key="test-key-not-real", min_interval_s=0, max_retries=2, review_batch_size=4, fallback_models=[])
    run = _without_findings(analyse(FIXTURES / "loyalty_cashback.md", settings, MockProvider(cashback_answers)))
    run.findings = [_finding(1, FindingType.AMBIGUITY)]
    run.summary = summarise(run)
    run.readiness = decide(run)
    report = render_markdown(run)
    for label, _ in KEY_TYPES:
        assert _row(report, label) == f"| {label} | 0 | — |"
