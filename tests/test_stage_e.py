"""Stage E regressions: duplicate handling, critic consistency, severity calibration, pair coverage, scope omissions and
report clean-up. Each test names the failure of the preserved candidate it guards against. Documents are synthetic; the
scripted model answers never reach the network.
"""
from __future__ import annotations

import pytest

from reqsentinel import errors
from reqsentinel.ingest import load_document
from reqsentinel.llm.mock import MockProvider
from reqsentinel.models import (
    BlockRole,
    Category,
    Evidence,
    Finding,
    FindingType,
    Impact,
    OwnerQuestion,
    PassStatus,
    Scope,
    SemanticCheck,
    SemanticVerdict,
    Severity,
    SourceSpan,
    Verification,
)
from reqsentinel.pipeline import critic as critic_module
from reqsentinel.pipeline.critic import group_candidates, pack_batches
from reqsentinel.pipeline.decide import decision_queue
from reqsentinel.pipeline.run import analyse
from reqsentinel.pipeline.severity import assign_severity
from reqsentinel.pipeline.stages import MAX_PAIRS, scope_observations
from reqsentinel.report.markdown import render_markdown

from .conftest import critic_candidates, supporting_critic
from .test_milestone2 import _block_with, _set_finding, _settings, scripted

PAYMENTS = ("# Платежи\n\n* **PM-1.** Платёж подтверждается одноразовым кодом из SMS.\n"
            "* **PM-2.** Одноразовый код действует 3 минуты, после чего отклоняется.\n"
            "* **PM-3.** Платёж отклоняется, если сумма превышает лимит карты.\n")
CORE = {"conflicting_obligations": True, "blocks_implementation": True, "blocks_testing": True,
        "customer_or_money_impact": True, "core_business_flow": True}


def _doc(tmp_path, text=PAYMENTS):
    path = tmp_path / "doc.md"
    path.write_text(text, encoding="utf-8")
    return path, load_document(path)


def _run(tmp_path, findings, critic, text=PAYMENTS, seen=None):
    """`critic(prompt, ids, reconcile)` returns {title: verdict overrides}; ids maps titles to candidate ids."""
    path, document = _doc(tmp_path, text)

    def answer(prompt):
        ids = {title: candidate_id for candidate_id, title in critic_candidates(prompt)}
        reconcile = "Task: settle disagreements" in prompt
        result = critic(prompt, ids, reconcile)
        if isinstance(result, Exception):
            raise result
        return supporting_critic(prompt, result)

    handler = scripted(document, set_answers={"set_review": {"findings": findings(document)}}, critic=answer,
                       seen=seen if seen is not None else {})
    provider = MockProvider(handler)
    return analyse(path, _settings(), provider), provider


def _published(run, title):
    return next((finding for finding in run.findings if finding.title == title), None)


def _rejected(run, title):
    return next((finding for finding in run.rejected_findings if finding.title == title), None)


def _pair(document):
    first = _block_with(document, "PM-1")
    return [
        # stage 5Р: both are «a missing element» — only the same kind of defect can be a repeat (test_stage_5r.py)
        _set_finding("Код не описан", "set_complete", "omission", [(first, "Платёж подтверждается одноразовым кодом из SMS")]),
        _set_finding("Тип кода не задан", "set_complete", "incomplete", [(first, "одноразовым кодом из SMS")]),
    ]


# --------------------------------------------------------------------------- 1. duplicates keep their evidence


def test_confirmed_duplicate_is_folded_into_its_target_with_its_quotation(tmp_path):
    """Before: an accepted duplicate was dropped and nothing of it reached the published finding."""
    run, _ = _run(tmp_path, _pair, lambda prompt, ids, reconcile: {
        "Тип кода не задан": {"verdict": "DUPLICATE", "duplicate_of": ids["Код не описан"]}})
    kept, dropped = _published(run, "Код не описан"), _rejected(run, "Тип кода не задан")
    assert dropped is not None and dropped.duplicate and dropped.semantic.verdict is SemanticVerdict.DUPLICATE
    assert [item.title for item in kept.merged] == ["Тип кода не задан"]
    assert {span.quote for span in dropped.verified_spans} <= {span.quote for span in kept.verified_spans}
    # the rejection names the published finding, not the internal candidate id
    note = " ".join(dropped.verification_notes)
    assert f"объединён с замечанием {kept.id}" in note and "C0" not in note
    markdown = render_markdown(run)
    assert "Та же проблема найдена также как" in markdown and "«Тип кода не задан»" in markdown


def test_duplicate_of_a_refuted_target_gets_its_own_verdict_in_reconciliation(tmp_path):
    """Before (F-032/F-034/F-037): an unconfirmed duplicate claim was published as «not checked» with no verdict at all."""
    def critic(prompt, ids, reconcile):
        if reconcile:
            return {"Тип кода не задан": {"verdict": "SUPPORTED", "impact": {"blocks_testing": True}}}
        return {"Код не описан": {"verdict": "INSUFFICIENT_EVIDENCE"},
                "Тип кода не задан": {"verdict": "DUPLICATE", "duplicate_of": ids["Код не описан"]}}

    seen: dict = {}
    run, _ = _run(tmp_path, _pair, critic, seen=seen)
    assert "critic_reconcile" in seen and "why_listed: unconfirmed_duplicate" in seen["critic_reconcile"]
    assert "earlier_verdict: DUPLICATE" in seen["critic_reconcile"]
    judged = _published(run, "Тип кода не задан")
    assert judged is not None and judged.semantic.verdict is SemanticVerdict.SUPPORTED and not judged.duplicate


def test_duplicate_claim_left_unconfirmed_is_published_not_discarded(tmp_path):
    """A candidate is never lost on the critic's word alone, even when the reconciliation call fails."""
    def critic(prompt, ids, reconcile):
        if reconcile:
            return errors.LLMError("Модель отклонила запрос (SAFETY).", None)
        return {"Код не описан": {"verdict": "INSUFFICIENT_EVIDENCE"},
                "Тип кода не задан": {"verdict": "DUPLICATE", "duplicate_of": ids["Код не описан"]}}

    run, _ = _run(tmp_path, _pair, critic)
    kept = _published(run, "Тип кода не задан")
    assert kept is not None and kept.semantic.verdict is SemanticVerdict.NOT_CHECKED and not kept.duplicate
    record = next(record for record in run.passes if record.id == "critic")
    assert any("Сверка расхождений критика не выполнена" in note for note in record.notes)


# --------------------------------------------------------------------------- 2. consistent verdicts


@pytest.fixture
def separate_batches(monkeypatch):
    """Force every candidate into its own critic batch — the situation in which the candidate got opposite verdicts."""
    monkeypatch.setattr(critic_module, "pack_batches", lambda groups, cap=12: [[item] for group in groups for item in group])


def test_opposite_verdicts_on_related_candidates_are_reconciled(tmp_path, separate_batches):
    """Before (F-002 vs X-023, F-035 vs X-018): equivalent candidates in different batches got SUPPORTED and INSUFFICIENT."""
    def critic(prompt, ids, reconcile):
        if reconcile:
            return {"Код не описан": {"verdict": "SUPPORTED", "impact": {"blocks_testing": True}},
                    "Тип кода не задан": {"verdict": "DUPLICATE", "duplicate_of": ids["Код не описан"]}}
        return {"Тип кода не задан": {"verdict": "INSUFFICIENT_EVIDENCE"},
                "Код не описан": {"impact": {"blocks_testing": True}}}

    seen: dict = {}
    run, _ = _run(tmp_path, _pair, critic, seen=seen)
    assert "why_listed: conflict" in seen["critic_reconcile"]
    kept = _published(run, "Код не описан")
    assert kept.semantic.verdict is SemanticVerdict.SUPPORTED and [item.title for item in kept.merged] == ["Тип кода не задан"]


def test_unresolved_disagreement_is_not_published_as_a_confirmed_defect(tmp_path, separate_batches):
    def critic(prompt, ids, reconcile):
        if reconcile:
            return errors.LLMError("Модель отклонила запрос (SAFETY).", None)
        return {"Тип кода не задан": {"verdict": "INSUFFICIENT_EVIDENCE"}, "Код не описан": {"impact": CORE}}

    run, _ = _run(tmp_path, _pair, critic)
    disputed = _published(run, "Код не описан")
    assert disputed.category is Category.QUESTION and disputed.semantic.verdict is SemanticVerdict.REQUIRES_CLARIFICATION
    assert "противоположный вердикт" in disputed.semantic.reasoning
    assert not any(finding.category is Category.DEFECT for finding in run.findings if finding.title == "Код не описан")
    assert _rejected(run, "Тип кода не задан").semantic.verdict is SemanticVerdict.INSUFFICIENT_EVIDENCE


def _finding(block_id, quote, title, explanation="Пояснение."):
    span = SourceSpan(block_id=block_id, quote=quote, location=f"строка {block_id[1:]}")
    return Finding(scope=Scope.SET, criterion="set_complete", type=FindingType.AMBIGUITY, severity=Severity.MAJOR,
                   title=title, explanation=explanation, verification=Verification.VERIFIED,
                   evidence=[Evidence(block_id=block_id, claimed_quote=quote, verified=True, span=span)])


def test_related_candidates_far_apart_are_judged_in_one_batch():
    """Before: batches were cut in candidate order, so the same problem found by two passes was judged twice, apart."""
    first = _finding("B010", "Лимит перевода 100 000 тенге", "Лимит перевода задан без периода",
                     "Лимит перевода в тенге не привязан к периоду.")
    unrelated = [_finding(f"B{100 + index:03d}", f"Фраза номер {index}", f"Тема {word}", f"Пояснение {word}.")
                 for index, word in enumerate(["доставка", "журнал", "экспорт", "отчёт", "архив", "роль", "пароль", "адрес",
                                               "телефон", "валюта", "язык", "шрифт", "цвет"])]
    last = _finding("B010", "Лимит перевода 100 000 тенге", "Период лимита перевода не указан",
                    "Для лимита перевода в тенге период не определён.")
    pending = [first, *unrelated, last]
    for number, finding in enumerate(pending, start=1):
        finding.candidate_id = f"C{number:02d}"
    batches = pack_batches(group_candidates(pending))
    assert any(first in batch and last in batch for batch in batches)
    assert len(batches) == 2 and all(len(batch) <= 12 for batch in batches)


# --------------------------------------------------------------------------- 3. severity follows business consequence


def _proven(impact: dict, places: int = 1, material: bool = True, conflict: bool = False) -> Finding:
    """A supported finding with the given impact facts. Stage 5Н: by default it also carries an established, blocking
    materiality record with a quotation found in the source — what a critical item needs besides the facts."""
    from reqsentinel.models import Materiality

    finding = _finding("B010", "Лимит перевода 100 000 тенге", "Лимит")
    if conflict:  # stage 5П: only a conflict of two obligations can be critical
        finding.type = FindingType.CONTRADICTION
    if material:
        needed = SourceSpan(block_id="B010", quote="Лимит перевода 100 000 тенге", location="строка 1")
        finding.materiality = Materiality(
            obligation="Лимит перевода", consequence="Без значения лимита перевод нельзя ни отклонить, ни принять.",
            depends_on=[Evidence(block_id="B010", claimed_quote=needed.quote, verified=True, span=needed)], blocking=True,
            disposition="confirmed_defect", established=True)
    for index in range(1, places):
        span = SourceSpan(block_id=f"B02{index}", quote="Другая фраза", location="строка 2")
        finding.evidence.append(Evidence(block_id=span.block_id, claimed_quote=span.quote, verified=True, span=span))
    finding.semantic = SemanticCheck(verdict=SemanticVerdict.SUPPORTED, method="llm_critic")
    finding.impact_flags = Impact(**impact)
    finding.confidence = 0.8
    return finding


def test_critical_requires_the_consequence_to_hit_the_core_business_flow():
    """Before: 11 of 37 defects were critical — every flag set by the critic made an edge case critical."""
    edge = _proven({**CORE, "core_business_flow": False})
    assign_severity(edge)
    assert edge.severity is Severity.MAJOR and "частным сценарием" in edge.severity_basis
    core = _proven(CORE, conflict=True)  # an established materiality record and a conflict of obligations
    assign_severity(core)
    assert core.severity is Severity.CRITICAL and "основной бизнес-сценарий" in core.severity_basis


def test_impact_facts_alone_do_not_make_an_item_critical_the_source_has_to_show_the_blocker():
    """Stage 5М replaces the rule of stage E («the number of places plays no part»): in stage D five of nine critical
    items were not defects, and a control document was declared not ready. The same facts are critical when the item's
    own quotations stand at two places of the document, and major, with the reason printed, when they stand at one."""
    from reqsentinel.pipeline.severity import UNDEMONSTRATED_CAP

    # stage 5Н: the number of places is neither sufficient nor necessary — the same facts with two unrelated places and
    # no materiality record are major; with a record whose dependent place is quoted from the source, one place is enough
    bare_one, bare_two = _proven(CORE, places=1, material=False), _proven(CORE, places=2, material=False)
    shown = _proven(CORE, places=2, conflict=True)  # stage 5П: a conflict
    for item in (bare_one, bare_two, shown):
        assign_severity(item)
    assert shown.severity is Severity.CRITICAL
    assert bare_one.severity is bare_two.severity is Severity.MAJOR
    assert UNDEMONSTRATED_CAP in bare_one.severity_basis and UNDEMONSTRATED_CAP in bare_two.severity_basis


# --------------------------------------------------------------------------- 4. pair coverage


RULES = "# Переводы\n\n" + "".join(f"* **TR-{index}.** Лимит перевода для клиента группы {index} составляет {index} 000 тенге.\n"
                                   for index in range(1, 10))


def test_more_rule_pairs_than_the_old_limit_are_examined_one_by_one(tmp_path):
    """Before: only the 25 strongest pairs were given to the model and 80 of 105 were never compared."""
    path, document = _doc(tmp_path, RULES)
    seen: dict = {}
    analyse(path, _settings(), MockProvider(scripted(document, seen=seen)))
    hints = seen["set_logic"].split("<pairs_to_examine>", 1)[1].split("</pairs_to_examine>", 1)[0]
    assert hints.count("↔") == 36 > 25 and MAX_PAIRS >= 36  # 9 rules sharing terms and money: all 36 pairs
    # official run of stage 5Г: with 60 pairs the model answered only the notable ones (7 of 60 confirmed); the method
    # now asks for an entry per listed pair, and the pass still counts only the pairs that have one
    assert "Return one `pairs` entry for every listed pair" in seen["set_logic"]


def test_contract_internal_pairs_are_routed_to_the_interface_pass(tmp_path):
    api = ("# API\n\n## Параметры\n\n| Поле | Тип | Описание |\n| --- | --- | --- |\n| `amount` | integer | Порог |\n"
           "| `cardId` | string | Карта |\n\n## Ответ\n\n* Поле `amount` возвращается в ответе.\n* Поле `cardId` возвращается в ответе.\n")
    path, document = _doc(tmp_path, api)
    kinds = {block.id: "interface" for block in document.blocks}
    seen: dict = {}
    run = analyse(path, _settings(), MockProvider(scripted(document, kinds=kinds, seen=seen)))
    logic = next(record for record in run.passes if record.id == "set_logic")
    interface = next(record for record in run.passes if record.id == "set_interface")
    assert any("связанных только общими полями или методом: 3" in note for note in logic.notes)
    assert seen["set_logic"].count("↔") == 3  # pairs with shared terms stay with the rule-conflict pass
    listed = seen["set_interface"].split("<pairs_to_examine>", 1)[1].split("</pairs_to_examine>", 1)[0]
    assert listed.count("↔") == 3 and any("Пар элементов контракта" in note for note in interface.notes)


# --------------------------------------------------------------------------- 5. scope omissions are looked at


CHECKLIST = ("# Требования\n\n* **FR-1.** Платёж проводится после подтверждения кодом.\n\n"
             "Оплата → проверка лимита → списание → уведомление клиента.\n\n## Ревью\n\n"
             "| Проверка | Создано | Проверено | Примечания |\n| --- | --- | --- | --- |\n"
             "| Реализация предусматривает схему отката решений | Да / Нет / Не требуется | Да / Нет | При невозможности отката — скрытие |\n"
             "| Да / Нет | Да / Нет | Да / Нет | |\n| Версия | Да / Нет | Да / Нет | |\n")


def test_unanswered_checklist_items_and_prose_flows_are_pointed_out_to_the_completeness_pass(tmp_path):
    """Before: the document's own unanswered checklist and its flows never reached the omission analysis."""
    _, document = _doc(tmp_path, CHECKLIST)
    roles = {}
    for block in document.blocks:
        if block.kind.value == "table_row":
            roles[block.id] = BlockRole.TEMPLATE
        elif "→" in block.text:
            roles[block.id] = BlockRole.CONTEXT
    lines = scope_observations(document, roles)
    item = next(line for line in lines if "пункт чек-листа" in line)
    assert "«Реализация предусматривает схему отката решений»" in item and "примечание в шаблоне" in item
    assert not any("«Версия»" in line for line in lines)  # too short to name a topic; an all-choice row names none
    assert any("описание процесса" in line and "списание" in line for line in lines)


# --------------------------------------------------------------------------- 6. report


def _question(title, question, block_id, severity, category=Category.QUESTION):
    finding = _finding(block_id, "Фраза", title)
    finding.category, finding.severity = category, severity
    finding.owner_question = OwnerQuestion(question=question)
    return finding


def test_owner_decisions_are_ordered_by_importance_and_not_repeated():
    """Before: questions came first whatever their weight, and the same question was asked three times."""
    minor = _question("Мелкий вопрос", "Какой шрифт использовать в письме клиенту?", "B050", Severity.MINOR)
    major = _question("Статус ошибки", "Каким статусом возвращается ошибка проверки суммы: 200 или 400?", "B010", Severity.MAJOR)
    critical = _question("Код ответа", "Каким статусом возвращается ошибка проверки суммы — 200 с ERROR или 400?", "B010",
                         Severity.CRITICAL, Category.DEFECT)
    for number, finding in enumerate([minor, major, critical], start=1):
        finding.id = f"F-{number:03d}"
    queue = decision_queue([minor, major, critical])
    assert [entry[0].id for entry in queue] == ["F-003", "F-001"]
    assert [item.id for item in queue[0][1]] == ["F-002"]


def test_internal_block_and_candidate_ids_do_not_reach_the_report(tmp_path):
    """Before: model text in the report said «[B033]» and «уже поставлен в C26»."""
    def findings(document):
        block = _block_with(document, "PM-2")
        return [_set_finding("Срок кода", "set_complete", "ambiguity", [(block, "Одноразовый код действует 3 минуты")],
                             explanation=f"Срок в [{block}] не согласован с {block}; см. также C01.")]

    run, _ = _run(tmp_path, findings, lambda prompt, ids, reconcile: {})
    finding = _published(run, "Срок кода")
    block = finding.verified_spans[0].block_id
    location = run.document.block(block).location()
    # stage 5D: the location takes the case its preposition needs («в строке 4», «со строкой 4»), never «в строка 4»
    assert block not in finding.explanation and location not in finding.explanation
    assert "в " + location.replace("строка", "строке") in finding.explanation
    assert "со " + location.replace("строка", "строкой") in finding.explanation
    assert "C01" not in finding.explanation and finding.id in finding.explanation
    assert finding.verified_spans[0].quote in run.document.block(block).text  # quotations are cut from the source, untouched


def test_a_pass_with_unconfirmed_units_is_reported_as_partial(tmp_path):
    path, document = _doc(tmp_path, RULES)
    run = analyse(path, _settings(), MockProvider(scripted(document)))  # the scripted logic pass confirms no pairs
    logic = next(record for record in run.passes if record.id == "set_logic")
    assert logic.status is PassStatus.DONE and logic.unconfirmed
    row = next(line for line in render_markdown(run).splitlines() if line.startswith(f"| {logic.title}"))
    assert "выполнен частично" in row


# --------------------------------------------------------------------------- 7. accepted without an impact assessment


def test_question_without_impact_is_asked_again_and_published_with_its_grade(tmp_path):
    """Before (dev pilot of stage 5Г): REQUIRES_CLARIFICATION verdicts came without `impact`; the questions were published
    «not checked», were never asked again, and their duplicates were published separately."""
    def critic(prompt, ids, reconcile):
        if reconcile:
            return {"Код не описан": {"verdict": "REQUIRES_CLARIFICATION", "impact": {"blocks_testing": True}},
                    "Тип кода не задан": {"verdict": "DUPLICATE", "duplicate_of": ids["Код не описан"]}}
        return {"Код не описан": {"verdict": "REQUIRES_CLARIFICATION", "impact": None},
                "Тип кода не задан": {"verdict": "DUPLICATE", "duplicate_of": ids["Код не описан"]}}

    seen: dict = {}
    run, _ = _run(tmp_path, _pair, critic, seen=seen)
    assert "required for SUPPORTED and REQUIRES_CLARIFICATION" in seen["critic_01"]  # the method asks for it
    assert "why_listed: missing_impact" in seen["critic_reconcile"]
    question = _published(run, "Код не описан")
    assert question.semantic.verdict is SemanticVerdict.REQUIRES_CLARIFICATION and question.impact_flags.blocks_testing
    assert question.category is Category.QUESTION
    assert [item.title for item in question.merged] == ["Тип кода не задан"]
    assert _published(run, "Тип кода не задан") is None


def test_duplicate_of_an_ungraded_item_is_merged_not_published_twice(tmp_path):
    """Still no impact after reconciliation: the item stays unverified (no severity is invented), keeps the critic's
    words, and the candidate called its duplicate folds into it with its quotation instead of a second «not checked»."""
    def critic(prompt, ids, reconcile):
        return {"Код не описан": {"verdict": "REQUIRES_CLARIFICATION", "impact": None,
                                  "reasoning": "Формат одноразового кода в документе не задан."},
                "Тип кода не задан": {"verdict": "DUPLICATE", "duplicate_of": ids["Код не описан"]}}

    run, _ = _run(tmp_path, _pair, critic)
    kept = _published(run, "Код не описан")
    assert kept.semantic.verdict is SemanticVerdict.NOT_CHECKED and "критик не оценил влияние" in kept.semantic.reasoning
    assert "Формат одноразового кода в документе не задан" in kept.semantic.reasoning
    assert kept.impact_flags is None and kept.severity is not Severity.CRITICAL
    assert [item.title for item in kept.merged] == ["Тип кода не задан"]
    dropped = _rejected(run, "Тип кода не задан")
    assert _published(run, "Тип кода не задан") is None and dropped is not None and dropped.duplicate
    assert {span.quote for span in dropped.verified_spans} <= {span.quote for span in kept.verified_spans}
