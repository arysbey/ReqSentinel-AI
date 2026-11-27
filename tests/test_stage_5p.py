"""Stage 5П: one whole-document reading as a further source of candidates; critical only for a demonstrated conflict;
a common part moved by the repeat check is not a refuted part."""
from __future__ import annotations

from reqsentinel.config import Settings, load_settings
from reqsentinel.ingest import load_document
from reqsentinel.llm.base import Budget, StructuredClient
from reqsentinel.llm.mock import MockProvider
from reqsentinel.models import Category, FindingType, Materiality, PassStatus, Requirement, Scope, SourceSpan
from reqsentinel.pipeline.narrowing import RELOCATED_BY, RELOCATED_NOTE, narrow
from reqsentinel.pipeline.stages import WHOLE_ID, whole_document_pass
from reqsentinel.pipeline.verify import block_owners
from reqsentinel.pipeline.wire import WireRestatement
from reqsentinel.report.markdown import SOURCE_RU

TEXT = """# Перевод

- **FR-1.** Система должна показывать клиенту актуальный курс перед подтверждением перевода.
- **FR-2.** Лимит одного перевода составляет 100 000 тенге.

## Параметры

Лимит одного перевода: 50 000 тенге.
"""


def _document(tmp_path):
    path = tmp_path / "doc.md"
    path.write_text(TEXT, encoding="utf-8")
    return load_document(path)


def _setup(tmp_path, answer):
    document = _document(tmp_path)
    blocks = {name: next(block for block in document.blocks if name in block.text) for name in ("FR-1.", "FR-2.", "50 000")}
    requirements = []
    for number, name in enumerate(("FR-1.", "FR-2."), start=1):
        block = blocks[name]
        span = SourceSpan(block_id=block.id, quote=block.text, location="строка", line_start=block.line_start,
                          line_end=block.line_end)
        requirements.append(Requirement(id=f"REQ-{number:03d}", original_id=name.rstrip("."), kind="functional",
                                        statement=block.text, block_ids=[block.id], spans=[span]))
    owners = block_owners(requirements)
    calls = []

    def handler(stage, system, prompt):
        calls.append((stage, prompt))
        return answer(blocks)

    client = StructuredClient(provider=MockProvider(handler), budget=Budget(10, 1_000_000), min_interval_s=0)
    return document, blocks, requirements, owners, client, calls


def _answer(blocks):
    def quote(name, text):
        return {"block_id": blocks[name].id, "quote": text}

    return {"requirements_found": 2, "findings": [
        {"scope": "requirement", "criterion": "verifiable", "type": "unverifiable", "severity": "minor",
         "title": "Слово «актуальный» не измеримо", "explanation": "Не сказано, какая задержка курса допустима.",
         "evidence": [quote("FR-1.", "показывать клиенту актуальный курс")], "confidence": 0.8},
        {"scope": "set", "criterion": "set_consistent", "type": "contradiction", "severity": "critical",
         "title": "Два разных лимита перевода", "explanation": "Лимит назван 100 000 и 50 000 тенге.",
         "evidence": [quote("FR-2.", "Лимит одного перевода составляет 100 000 тенге"),
                      quote("50 000", "Лимит одного перевода: 50 000 тенге")], "confidence": 0.9},
        {"scope": "requirement", "criterion": "complete", "type": "omission", "severity": "major",
         "title": "Выдуманная цитата", "explanation": "Этой фразы в документе нет, кандидат не должен пройти.",
         "evidence": [quote("FR-1.", "такого текста в документе нет совсем")], "confidence": 0.9},
    ]}


def test_the_whole_document_reading_gives_verified_candidates_linked_to_their_requirements(tmp_path):
    document, blocks, requirements, owners, client, calls = _setup(tmp_path, _answer)
    result = whole_document_pass(client, document, requirements, owners)
    assert [stage for stage, _ in calls] == ["set_whole"] and "<document" in calls[0][1]  # one request, the whole text
    record = result.record
    assert record.id == WHOLE_ID and record.status is PassStatus.DONE and record.candidates == 3
    vague, conflict, invented = result.candidates
    assert all(item.found_by == WHOLE_ID and item.semantic is None for item in result.candidates)  # candidates only
    assert vague.anchored and vague.scope is Scope.REQUIREMENT and vague.requirement_ids == ["REQ-001"]
    assert vague.verified_spans[0].quote in blocks["FR-1."].text  # the quotation is cut from the source
    assert conflict.anchored and conflict.scope is Scope.SET and conflict.type is FindingType.CONTRADICTION
    assert len({span.line_start for span in conflict.verified_spans}) == 2
    assert not invented.anchored  # a quotation that is not in the source never reaches the critic
    assert WHOLE_ID in SOURCE_RU


def test_a_requirement_criterion_on_text_outside_the_requirements_becomes_a_set_level_candidate(tmp_path):
    def answer(blocks):
        return {"requirements_found": 2, "findings": [
            {"scope": "requirement", "criterion": "unambiguous", "type": "ambiguity", "severity": "minor",
             "title": "Лимит в таблице параметров", "explanation": "Не сказано, к какому переводу относится этот лимит.",
             "evidence": [{"block_id": blocks["50 000"].id, "quote": "Лимит одного перевода: 50 000 тенге"}],
             "confidence": 0.7}]}

    document, _, requirements, owners, client, _ = _setup(tmp_path, answer)
    (finding,) = whole_document_pass(client, document, requirements, owners).candidates
    assert finding.anchored and finding.scope is Scope.SET and finding.criterion == "set_complete"


def test_a_failed_whole_document_request_fails_only_that_pass(tmp_path):
    def answer(blocks):
        return {"requirements_found": "много"}  # does not pass the schema

    document, _, requirements, owners, client, _ = _setup(tmp_path, answer)
    result = whole_document_pass(client, document, requirements, owners)
    assert result.record.status is PassStatus.FAILED and result.candidates == [] and result.error is None


def test_the_pass_is_on_for_real_entry_points_and_off_for_settings_built_in_code(monkeypatch):
    assert Settings(api_key="k").whole_document is False  # scripted tests written before the pass
    monkeypatch.delenv("REQSENTINEL_WHOLE_DOCUMENT", raising=False)
    assert load_settings().whole_document is True  # the CLI, the web interface and the evaluation runner
    monkeypatch.setenv("REQSENTINEL_WHOLE_DOCUMENT", "0")
    assert load_settings().whole_document is False


def test_a_common_part_moved_by_the_repeat_check_does_not_turn_a_confirmed_defect_into_a_recommendation(tmp_path):
    from reqsentinel.models import Evidence, Finding, OwnerQuestion

    document = _document(tmp_path)
    block = next(item for item in document.blocks if "FR-2." in item.text)
    span = SourceSpan(block_id=block.id, quote="Лимит одного перевода составляет 100 000 тенге", location="строка 4",
                      line_start=block.line_start, line_end=block.line_end)

    def item(category, question=None):
        return Finding(scope=Scope.SET, criterion="set_complete", type=FindingType.OMISSION, severity="major",
                       category=category, title="Валюта лимита и канал уведомления не заданы",
                       explanation="Не указана валюта лимита перевода. Не указан канал e-mail уведомления.",
                       evidence=[Evidence(block_id=block.id, claimed_quote=span.quote, verified=True, span=span)],
                       owner_question=question, confidence=0.9,
                       materiality=Materiality(obligation="Система применяет лимит и уведомляет по e-mail",
                                               consequence="Без канала e-mail уведомление о лимите нельзя отправить.",
                                               disposition="confirmed_defect", established=True, blocking=True))

    restatement = WireRestatement(explanation="Не указана валюта лимита перевода.",
                                  removed=["Не указан канал e-mail уведомления."])
    moved = item(Category.DEFECT)
    assert narrow(moved, restatement, RELOCATED_BY, "Общая часть описана в другом замечании.") is None
    assert moved.category is Category.DEFECT and RELOCATED_NOTE in moved.verification_notes
    assert not moved.materiality.established and not moved.materiality.blocking  # the record no longer counts as shown
    refuted = item(Category.DEFECT)
    assert narrow(refuted, restatement, "критик", "Часть не доказана.") is None
    assert refuted.category is Category.RECOMMENDATION  # a refuted part took the record's basis with it
    asked = item(Category.QUESTION, OwnerQuestion(question="Каким каналом отправляется уведомление по e-mail?"))
    assert narrow(asked, restatement, RELOCATED_BY, "Общая часть описана в другом замечании.") is None
    assert asked.owner_question is None and asked.category is Category.RECOMMENDATION  # no question left to ask


def test_the_run_executes_the_whole_document_pass_between_the_set_review_and_the_critic(settings, tmp_path):
    from dataclasses import replace

    from reqsentinel.models import RunMode
    from reqsentinel.pipeline.run import analyse

    from .conftest import FIXTURES, cashback_answers

    calls = []

    def handler(stage, system, prompt):
        calls.append(stage)
        if stage == "set_whole":
            return {"requirements_found": 6, "findings": []}
        return cashback_answers(stage, system, prompt)

    off = analyse(FIXTURES / "loyalty_cashback.md", settings, MockProvider(handler))
    assert "set_whole" not in calls and WHOLE_ID not in {record.id for record in off.passes}
    calls.clear()
    on = analyse(FIXTURES / "loyalty_cashback.md", replace(settings, whole_document=True), MockProvider(handler))
    assert calls.count("set_whole") == 1
    assert calls.index("set_review") < calls.index("set_whole") < min(i for i, stage in enumerate(calls) if stage.startswith("critic_"))
    record = next(item for item in on.passes if item.id == WHOLE_ID)
    assert record.status is PassStatus.DONE and record.candidates == 0 and record.units_checked == 1
    assert on.passport.mode is RunMode.MOCK and on.passport.status == off.passport.status
    # stage 5Р: with the reading on, the per-requirement candidates are not published (tests/test_stage_5r.py)
    assert not any(finding.found_by == "review_each" for finding in on.findings)
