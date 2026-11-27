"""Stage 5К regressions: the mechanisms behind the defects of the rejected official candidate of 5И.

Each test names the mechanism, not the organizer document: a finding of a rule about an external standard is not an
internal inconsistency; the repeat check compares recommendations and does not keep two items apart because one cites
a standard's number; a valid deletion is not refused because of how the text was split into sentences; a cut leaves no
hanging punctuation, no condition without its statement and no title that only retells a rule; the type follows the
claim that is left after the critic's narrowing; the set pass must answer every dimension; an inexact quotation that
contains a verbatim run of the cited block still points at that place. Synthetic documents and model answers only.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from reqsentinel.analysis.facts import collect
from reqsentinel.analysis.rules import run_rules
from reqsentinel.ingest import load_document
from reqsentinel.llm.schema import response_schema
from reqsentinel.models import Category, FindingType, Impact, Origin, PassStatus, Severity
from reqsentinel.pipeline import critic
from reqsentinel.pipeline.consolidate import consolidate, document_keys, keeps_distinct_values
from reqsentinel.pipeline.narrowing import PROGRAM_CUT, _sentences, _tidy, cut, derivation, narrow
from reqsentinel.pipeline.verify import verify_evidence
from reqsentinel.pipeline.wire import WireCritique, WireEvidence, WireLogicReview, WireRestatement

from .test_stage_5zh import Script, _client, _document, _item

ROOT = Path(__file__).parents[1]


# --------------------------------------------------------------------------- 1. sentences


def test_a_full_stop_inside_a_quotation_does_not_end_a_sentence():
    text = "Для 404 нет заголовка вида «#### 404. Unsuccessful — …», есть лишь JSON. Смысл взят из тела."
    assert _sentences(text) == ["Для 404 нет заголовка вида «#### 404. Unsuccessful — …», есть лишь JSON.",
                                "Смысл взят из тела."]
    assert _sentences("Код `a. b` задан. Поле пусто.") == ["Код `a. b` задан.", "Поле пусто."]


def test_a_short_last_word_is_not_an_abbreviation_when_a_new_sentence_follows():
    assert _sentences("Не сказано, что это: сумма или оба. Не определено иное.") == [
        "Не сказано, что это: сумма или оба.", "Не определено иное."]
    # a real abbreviation still belongs to what follows it, whatever follows
    assert _sentences("Ответ описан, см. C15 выше. Код не задан.") == ["Ответ описан, см. C15 выше.", "Код не задан."]
    assert _sentences("Срок указан в п. 5 договора. Иное не задано.") == ["Срок указан в п. 5 договора.", "Иное не задано."]


def _narrowable(tmp_path, title, explanation):
    document = _document(tmp_path, 1)
    return _item(document, 1, title=title, explanation=explanation)


def test_a_deletion_is_accepted_when_the_source_sentence_holds_a_quoted_full_stop(tmp_path):
    finding = _narrowable(tmp_path, "Статус оформлен не по шаблону",
                          "Для статуса нет строки в списке и нет заголовка вида «#### 404. Unsuccessful — …», есть лишь "
                          "тело ответа. У остальных статусов есть и строка, и заголовок.")
    restated = WireRestatement(explanation="Для статуса нет строки в списке, есть лишь тело ответа. У остальных статусов "
                                           "есть и строка.",
                               removed=["и нет заголовка вида «#### 404. Unsuccessful — …»", ", и заголовок"])
    assert narrow(finding, restated, "проверка повторов", "Заметка.") is None
    assert finding.explanation == restated.explanation and finding.original_wording.narrowed_by == ["проверка повторов"]


def test_a_middle_sentence_can_be_deleted_after_a_sentence_that_ends_with_a_short_word(tmp_path):
    finding = _narrowable(tmp_path, "Итог и повтор не определены",
                          "Не сказано, что такое итог: сумма, признак или оба. Не определено, чем одно событие отличается "
                          "от другого. Не указано, что повторное сообщение не отправляется.")
    restated = WireRestatement(explanation="Не сказано, что такое итог: сумма, признак или оба. Не указано, что повторное "
                                           "сообщение не отправляется.",
                               removed=["Не определено, чем одно событие отличается от другого."])
    assert narrow(finding, restated, "проверка повторов", "Заметка.") is None
    assert finding.explanation == restated.explanation


# --------------------------------------------------------------------------- 2. a named negated conjunct


def test_a_negated_conjunct_goes_only_when_the_check_named_it_in_full():
    source = "Для статуса нет строки в списке и нет заголовка раздела, есть лишь тело ответа."
    kept = "Для статуса нет строки в списке, есть лишь тело ответа."
    assert derivation(kept, source) == "negation"  # unnamed: refused as before
    from reqsentinel.pipeline.narrowing import _named

    assert derivation(kept, source, _named(source, ["и нет заголовка раздела"])) is None


@pytest.mark.parametrize(("kept", "source", "removed"), [
    # the negation is named, the word it negates stays: the claim would be reversed
    ("Запрос с неверным токеном отклоняется.", "Запрос с неверным токеном не отклоняется.", ["не"]),
    ("Запрос с неверным токеном отклоняется.", "Запрос с неверным токеном не отклоняется.", ["токеном не"]),
    # «без …» is a condition of the statement, not a conjunct
    ("Платёж не проводится.", "Платёж не проводится без подтверждения.", ["без подтверждения"]),
    # the only negation of the sentence may not leave it
    ("Сервис возвращает код ответа.", "Сервис не проверяет сумму и возвращает код ответа.", ["не проверяет сумму и"]),
])
def test_naming_a_fragment_does_not_let_a_negation_leave_words_that_stay(kept, source, removed):
    from reqsentinel.pipeline.narrowing import _named

    assert derivation(kept, source, _named(source, removed)) is not None


# --------------------------------------------------------------------------- 3. what a cut leaves behind


def test_a_cut_leaves_no_hanging_separator_or_connector():
    assert _tidy("достигнут снова в том же месяце, .") == "Достигнут снова в том же месяце."
    assert _tidy("Не указан формат поля field_1, и .") == "Не указан формат поля field_1."
    assert _tidy("Коды 400 , , 404 и тело.") == "Коды 400, 404 и тело."
    assert _tidy("Вопрос: что и как?") == "Вопрос: что и как?"  # nothing hanging: unchanged


def test_a_condition_whose_statement_was_cut_is_dropped_whole(tmp_path):
    finding = _narrowable(
        tmp_path, "Лимит сообщений конфликтует с правилом смены порога",
        "Правило А разрешает одно сообщение в месяц. Правило Б говорит, что после смены порога сообщение отправляется "
        "снова. Если порог достигнут, сообщение отправлено и порог достигнут снова, правила требуют противоположного.")
    assert cut(finding, ["правила требуют противоположного"]) == (
        "Правило А разрешает одно сообщение в месяц. Правило Б говорит, что после смены порога сообщение отправляется "
        "снова.")
    # a statement that stays after its other half is cut is kept, tidied
    finding.explanation = "Порог хранится в тенге, сумма хранится в тиынах, правила требуют противоположного."
    assert cut(finding, ["правила требуют противоположного"]) == "Порог хранится в тенге, сумма хранится в тиынах."


def test_a_restated_title_that_is_a_deletion_is_used_when_code_cuts_the_explanation(tmp_path):
    finding = _narrowable(
        tmp_path, "Лимит сообщений в месяц конфликтует с правилом смены порога",
        "Правило А разрешает одно сообщение в месяц. Правило Б говорит, что после смены порога сообщение отправляется "
        "снова. Если порог достигнут и достигнут снова, правила требуют противоположного.")
    restated = WireRestatement(title="Лимит сообщений в месяц и правило смены порога",
                               explanation="Правило А разрешает одно сообщение в месяц. Непонятно, нужно ли второе сообщение.",
                               removed=["конфликтует", "правила требуют противоположного"])
    assert narrow(finding, restated, "критик", "Заметка.") is None
    assert finding.original_wording.narrowed_by == [f"критик{PROGRAM_CUT}"]  # the model's explanation was refused
    assert finding.title == "Лимит сообщений в месяц и правило смены порога"  # not a sentence of the claim as a title
    assert finding.explanation.endswith("сообщение отправляется снова.") and ",." not in finding.explanation
    assert "Непонятно" not in finding.explanation and "противоположного" not in finding.explanation
    # a restated title that keeps a removed part is not used
    other = _narrowable(tmp_path, "Лимит сообщений в месяц конфликтует с правилом смены порога", finding.original_wording.explanation)
    kept_conflict = restated.model_copy(update={"title": "Лимит сообщений конфликтует с правилом"})
    assert narrow(other, kept_conflict, "критик", "Заметка.") is None and "конфликтует" not in other.title


# --------------------------------------------------------------------------- 4. the type follows the narrowed claim


def _verdict(conflicting: bool, restate: bool, verdict: str = "REQUIRES_CLARIFICATION"):
    entry = {"candidate_id": "C001", "verdict": verdict, "category": "question",
             "reasoning": "Явного противоречия нет: возможны два прочтения.",
             "impact": {"conflicting_obligations": conflicting, "blocks_testing": True},
             "owner_question": {"question": "Отправляется ли второе сообщение после смены порога?", "options": ["Да", "Нет"]}}
    if restate:
        entry["restatement"] = {"title": "Лимит сообщений в месяц и правило смены порога",
                                "explanation": "Правило А разрешает одно сообщение в месяц. Правило Б говорит, что после "
                                               "смены порога сообщение отправляется снова.",
                                "removed": ["конфликтует", "правила требуют противоположного"]}
    return WireCritique.model_validate({"verdicts": [entry]})


def _conflict(tmp_path):
    document = _document(tmp_path, 2)
    finding = _item(document, 1, title="Лимит сообщений в месяц конфликтует с правилом смены порога",
                    explanation="Правило А разрешает одно сообщение в месяц. Правило Б говорит, что после смены порога "
                                "сообщение отправляется снова. Если порог достигнут и достигнут снова, правила требуют "
                                "противоположного.")
    finding.type, finding.semantic = FindingType.CONTRADICTION, None
    return document, finding


def test_a_contradiction_the_critic_narrowed_to_a_question_is_no_longer_typed_as_a_conflict(tmp_path):
    document, finding = _conflict(tmp_path)
    critic._apply(document, [finding], _verdict(conflicting=False, restate=True))
    assert finding.category is Category.QUESTION and finding.type is FindingType.AMBIGUITY
    assert critic.RETYPED_NOTE in finding.verification_notes
    assert "противоположного" not in finding.explanation and "конфликтует" not in finding.title


def test_the_type_stays_when_the_conflict_is_confirmed_or_the_wording_was_not_narrowed(tmp_path):
    document, finding = _conflict(tmp_path)
    critic._apply(document, [finding], _verdict(conflicting=True, restate=True))
    assert finding.type is FindingType.CONTRADICTION  # the critic still sees incompatible obligations
    document, finding = _conflict(tmp_path)
    critic._apply(document, [finding], _verdict(conflicting=False, restate=False))
    assert finding.type is FindingType.CONTRADICTION  # the wording still states the conflict: the type describes it
    document, finding = _conflict(tmp_path)
    critic._apply(document, [finding], _verdict(conflicting=False, restate=True, verdict="SUPPORTED"))
    assert finding.type is FindingType.CONTRADICTION  # only a question about how two rules combine is retyped


# --------------------------------------------------------------------------- 5. a rule about an external standard


def _api(tmp_path):
    path = tmp_path / "api.md"
    path.write_text("# API\n\n## Изменение профиля\n\n`GET /profile/update` — изменяет адрес клиента.\n\n"
                    "## Чтение профиля\n\n`GET /profile` — возвращает адрес клиента.\n", encoding="utf-8")
    return load_document(path)


def test_a_safe_method_that_changes_state_is_nonconformance_to_the_standard_not_an_inconsistency(tmp_path):
    document = _api(tmp_path)
    found = [item for item in run_rules(document, collect(document))[0]
             if item.rule_id == "http.safe_method_changes_state"]
    assert len(found) == 1 and found[0].type is FindingType.NONCONFORMING
    assert found[0].reference and "RFC 9110" in found[0].explanation  # the normative reference stays


def test_the_independent_audit_accepts_the_published_rule_finding_with_its_one_place(tmp_path):
    """The mismatch of 5И: the pipeline published the rule's finding with one place as an `inconsistency`, and the
    independent audit — which was not changed — requires two places for that type."""
    from reqsentinel.pipeline.verify import block_owners, rule_finding

    document = _api(tmp_path)
    candidate = next(item for item in run_rules(document, collect(document))[0]
                     if item.rule_id == "http.safe_method_changes_state")
    finding = rule_finding(document, candidate, {}, block_owners([]))
    assert finding.verified_spans and finding.type is FindingType.NONCONFORMING
    spec = importlib.util.spec_from_file_location("evidence_audit_5k", ROOT / "tools" / "evidence_audit.py")
    audit = importlib.util.module_from_spec(spec)
    import sys

    sys.modules["evidence_audit_5k"] = audit
    spec.loader.exec_module(audit)
    assert finding.type.value not in audit.TWO_PLACES and "inconsistency" in audit.TWO_PLACES  # the audit rule is intact


# --------------------------------------------------------------------------- 6. the repeat check


def _rule_and_model(tmp_path):
    document = _document(tmp_path, 3)
    model = _item(document, 1, title="Запись поля field_1 описана как чтение",
                  explanation="Операция меняет поле field_1, но тип запроса указан как GET.")
    rule = _item(document, 2, block=1, title="Метод GET назначен операции, которая меняет данные",
                 explanation="По RFC 9110 (HTTP Semantics), разделы 9.2.1 и 9.3.1, метод GET безопасный: он не должен "
                             "менять состояние на сервере. В документе этот метод описывает операцию, которая меняет данные.")
    rule.origin, rule.rule_id, rule.type = Origin.RULE, "http.safe_method_changes_state", FindingType.NONCONFORMING
    rule.verification_notes.append("Источник правила: RFC 9110 (HTTP Semantics).")
    return document, model, rule


def test_a_standards_number_does_not_keep_a_rule_finding_apart_from_the_same_problem(tmp_path):
    document, model, rule = _rule_and_model(tmp_path)
    assert keeps_distinct_values(rule, model)  # the guard before 5К: «9110», «9.2.1» looked like the item's own values
    assert not keeps_distinct_values(rule, model, document_keys(document))

    def decide(stage, ids, prompt):
        assert not stage.startswith("consolidate_restate"), "a whole repeat is merged, not restated"
        return {"groups": [{"keep": model.candidate_id, "same": [rule.candidate_id], "reasoning": "Одна проблема."}]}

    client, _ = _client(Script(decide))
    outcome = consolidate(client, document, [model, rule])
    assert rule.duplicate and outcome.merged == [rule] and not model.duplicate
    basis = next(note for note in model.verification_notes if "http.safe_method_changes_state" in note)
    assert "RFC 9110" in basis and "9.2.1" in basis and "Источник правила" in basis  # the normative reference survives


def test_an_item_that_names_its_own_value_of_the_document_is_still_kept_apart(tmp_path):
    document = _document(tmp_path, 3)
    first = _item(document, 1, explanation="Для поля field_1 не указан формат хранения значения 1001.")
    second = _item(document, 2, block=1, title=first.title,
                   explanation="Для поля field_1 не указан формат, как и для поля field_3.")
    known = document_keys(document)
    assert "field_3" in known and keeps_distinct_values(second, first, known)  # field_3 is a field of the document
    second.explanation = "Для поля field_1 не указан формат по ISO 8601."
    assert not keeps_distinct_values(second, first, known)  # «8601» names nothing in the document


def test_recommendations_take_part_in_the_repeat_check_and_never_absorb_a_defect(tmp_path):
    document = _document(tmp_path, 3)
    defect = _item(document, 1, title="Раздел о поле field_1 не заполнен", explanation="Раздел о поле field_1 пуст.")
    first = _item(document, 2, block=1, category=Category.RECOMMENDATION, title="Правило о поле field_1 продублировано",
                  explanation="Правило о поле field_1 задано дважды.")
    second = _item(document, 3, block=1, category=Category.RECOMMENDATION, title="Дублирование правила о поле field_1",
                   explanation="Правило о поле field_1 повторено в двух местах.")
    seen: list[str] = []

    def decide(stage, ids, prompt):
        seen.extend(ids)
        return {"groups": [{"keep": second.candidate_id, "same": [first.candidate_id, defect.candidate_id],
                            "reasoning": "Одна проблема."}]}

    client, _ = _client(Script(decide))
    outcome = consolidate(client, document, [defect, first, second])
    assert set(seen) == {defect.candidate_id, first.candidate_id, second.candidate_id}  # recommendations are compared
    assert outcome.record.units_total == 3 and outcome.record.status is PassStatus.DONE
    assert not defect.duplicate and first.duplicate and second.duplicate  # the defect is the one that stays
    assert defect.category is Category.DEFECT and defect.severity is Severity.MAJOR


# --------------------------------------------------------------------------- 7. every dimension has to be answered


def test_the_logic_pass_schema_requires_the_dimensions_and_an_old_answer_is_still_read():
    schema = response_schema(WireLogicReview)
    assert "dimensions" in schema["required"]  # the model cannot leave the field out of a long answer
    old = WireLogicReview.model_validate_json(json.dumps({"pairs": [], "findings": []}))
    assert old.dimensions == []  # read as «nothing confirmed»: the pass reports every dimension as not assessed


def test_the_logic_prompt_asks_for_an_entry_per_dimension():
    text = (ROOT / "src" / "reqsentinel" / "pipeline" / "prompts.py").read_text(encoding="utf-8")
    assert "Return exactly five entries in `dimensions`" in text


# --------------------------------------------------------------------------- 8. an inexact quotation


def _flow(tmp_path):
    path = tmp_path / "flow.md"
    path.write_text("# Поток\n\nСервис расходов → push: передать последние четыре цифры карты и сумму при достижении "
                    "порога. Сервис расходов → настройки: получить порог карты.\n", encoding="utf-8")
    document = load_document(path)
    return document, next(block for block in document.blocks if "push" in block.text)


def test_an_inexact_quotation_is_anchored_to_its_verbatim_run_and_prints_only_source_text(tmp_path):
    document, block = _flow(tmp_path)
    quote = "передаёт в push последние четыре цифры карты и сумму при достижении порога"
    evidence = verify_evidence(document, WireEvidence(block_id=block.id, quote=quote))
    assert evidence.verified and evidence.span.quote in block.text  # cut from the source
    assert "последние четыре цифры карты и сумму при достижении порога" in evidence.span.quote
    assert "передаёт" not in evidence.span.quote and "не дословная" in evidence.reason  # the model's words are not printed


@pytest.mark.parametrize("quote", [
    "Сервис расходов передаёт остаток лимита клиента в мобильное приложение каждый день",  # fabricated
    "Процессинг сообщает сервису расходов о покупке",  # a retelling without a verbatim run
    "сервис расходов передаёт четыре цифры карты клиенту в сообщении о превышении",  # the run is too short
])
def test_a_quotation_without_a_long_verbatim_run_is_still_rejected(tmp_path, quote):
    document, block = _flow(tmp_path)
    evidence = verify_evidence(document, WireEvidence(block_id=block.id, quote=quote))
    assert not evidence.verified and evidence.span is None


def test_impact_facts_are_untouched_by_the_retype(tmp_path):
    document, finding = _conflict(tmp_path)
    critic._apply(document, [finding], _verdict(conflicting=False, restate=True))
    assert finding.impact_flags == Impact(blocks_testing=True)


# --------------------------------------------------------------------------- 9. one definition of «two places»


def _audit_module():
    import sys

    spec = importlib.util.spec_from_file_location("evidence_audit_5k_places", ROOT / "tools" / "evidence_audit.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["evidence_audit_5k_places"] = module
    spec.loader.exec_module(module)
    return module


def _two_quotes(tmp_path, second_block: int):
    from reqsentinel.models import Evidence, SourceSpan

    document = _document(tmp_path, 2)
    finding = _item(document, 1, title="Значение поля задано двумя способами",
                    explanation="Поле field_1 названо хранящим значение и хранящим операцию.")
    finding.type = FindingType.CONTRADICTION
    block = next(item for item in document.blocks if f"FR-{second_block}." in item.text)
    quote = "хранит значение"
    span = SourceSpan(block_id=block.id, quote=quote, location=block.location(), line_start=block.line_start,
                      line_end=block.line_end)
    finding.evidence.append(Evidence(block_id=block.id, claimed_quote=quote, verified=True, span=span))
    return finding


def test_two_quotations_of_one_line_are_one_place_for_the_pipeline_as_for_the_audit(tmp_path):
    from reqsentinel.pipeline.verify import ONE_PLACE_NOTE, places, settle_single_place

    audit = _audit_module()
    same_line = _two_quotes(tmp_path, second_block=1)
    spans = [item.span.model_dump() for item in same_line.evidence]
    assert places(same_line) == audit._distinct_places(spans) == 1  # the pipeline counts places as the audit does
    assert settle_single_place(same_line) and same_line.type is FindingType.AMBIGUITY
    assert ONE_PLACE_NOTE in same_line.verification_notes and len(same_line.verified_spans) == 2  # evidence is kept
    two_lines = _two_quotes(tmp_path, second_block=2)
    spans = [item.span.model_dump() for item in two_lines.evidence]
    assert places(two_lines) == audit._distinct_places(spans) == 2
    assert not settle_single_place(two_lines) and two_lines.type is FindingType.CONTRADICTION


def test_a_model_contradiction_inside_one_line_is_published_as_an_ambiguity_of_that_place(tmp_path):
    """Through the same check every model candidate passes (`verify_set_finding`): two different sentences of one line
    were two places for the pipeline and one for the audit — the finding is kept, with both quotations, as an ambiguity."""
    from reqsentinel.pipeline.verify import ONE_PLACE_NOTE, verify_set_finding
    from reqsentinel.pipeline.wire import WireSetFinding

    path = tmp_path / "units.md"
    path.write_text("# Правила\n\n* **R-1.** Порог задаётся в тенге. Порог хранится в тиынах.\n\n"
                    "* **R-2.** Сумма покупки хранится в тиынах.\n", encoding="utf-8")
    document = load_document(path)
    first = next(block for block in document.blocks if "R-1." in block.text)
    second = next(block for block in document.blocks if "R-2." in block.text)

    def candidate(*evidence):
        return WireSetFinding.model_validate({
            "criterion": "set_consistent", "type": "contradiction", "severity": "major", "title": "Единица порога задана дважды",
            "explanation": "Порог задаётся в тенге, а хранится в тиынах.", "impact": "Сравнение сумм даст ошибку.",
            "suggestion": "Указать одну единицу.", "requirement_ids": [], "confidence": 0.9,
            "evidence": [{"block_id": block.id, "quote": quote} for block, quote in evidence]})

    one_line = verify_set_finding(document, candidate((first, "Порог задаётся в тенге."), (first, "Порог хранится в тиынах.")),
                                  {}, {})
    assert one_line.verification.value == "verified" and len(one_line.verified_spans) == 2
    assert one_line.type is FindingType.AMBIGUITY and ONE_PLACE_NOTE in one_line.verification_notes
    audit = _audit_module()
    assert audit._distinct_places([span.model_dump() for span in one_line.verified_spans]) == 1
    two_lines = verify_set_finding(document, candidate((first, "Порог задаётся в тенге."), (second, "хранится в тиынах")),
                                   {}, {})
    assert two_lines.type is FindingType.CONTRADICTION and ONE_PLACE_NOTE not in two_lines.verification_notes
    assert audit._distinct_places([span.model_dump() for span in two_lines.verified_spans]) == 2
