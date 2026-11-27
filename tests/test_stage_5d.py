"""Stage 5D regressions: report wording, repeat check across places, evidence-based critic refutations, explicit scope
records, pair follow-up, severity by business consequence and the complete decision queue. Each test names the failure
it guards against. Documents and model answers are synthetic and independent of the official document; nothing reaches
the network.
"""
from __future__ import annotations

import re

from reqsentinel import errors
from reqsentinel.llm.mock import MockProvider
from reqsentinel.models import (
    Category,
    Evidence,
    Finding,
    FindingType,
    Impact,
    PassStatus,
    Scope,
    SemanticCheck,
    SemanticVerdict,
    Severity,
    SourceSpan,
    Verification,
)
from reqsentinel.pipeline.critic import RESIDUAL_NOTE, near_places
from reqsentinel.pipeline.decide import decision_queue
from reqsentinel.pipeline.run import analyse
from reqsentinel.pipeline.severity import assign_severity
from reqsentinel.pipeline.stages import ASPECT_RU
from reqsentinel.pipeline.wire import Aspect
from reqsentinel.report.markdown import render_markdown

from .conftest import supporting_critic
from .test_milestone2 import _block_with, _set_finding, _settings, scripted
from .test_stage_e import PAYMENTS, RULES, _doc, _proven, _published, _rejected

# --------------------------------------------------------------------------- helpers


def _span_finding(title, spans, requirement_ids=(), category=Category.DEFECT, severity=Severity.MAJOR, impact=None):
    finding = Finding(scope=Scope.SET, criterion="set_complete", type=FindingType.AMBIGUITY, severity=severity,
                      title=title, explanation="Пояснение.", verification=Verification.VERIFIED,
                      requirement_ids=list(requirement_ids), category=category,
                      evidence=[Evidence(block_id=block, claimed_quote="Фраза", verified=True,
                                         span=SourceSpan(block_id=block, quote="Фраза", location=f"строка {block[1:]}"))
                                for block in spans])
    finding.semantic = SemanticCheck(verdict=SemanticVerdict.SUPPORTED, method="llm_critic")
    finding.impact_flags = Impact(**(impact or {}))
    return finding


def _with_consolidation(base, groups, seen):
    """Wraps a scripted handler: the repeat check answers `groups(ids)`, ids = {title: candidate id} from its prompt."""
    def handler(stage, system, prompt):
        if stage == "consolidate":
            seen.setdefault(stage, prompt)
            ids = dict((title.strip(), cid) for cid, title in re.findall(r"^\[(C\d+)\] \w+ \| ([^|]+?) \|", prompt, re.M))
            result = groups(ids, prompt)
            if isinstance(result, Exception):
                raise result
            return {"groups": result}
        return base(stage, system, prompt)
    return handler


def _review(tmp_path, findings, critic=None, groups=None, text=PAYMENTS, seen=None):
    path, document = _doc(tmp_path, text)

    def answer(prompt):
        return supporting_critic(prompt, critic(prompt) if critic else None)

    seen = seen if seen is not None else {}
    base = scripted(document, set_answers={"set_review": {"findings": findings(document)}}, critic=answer, seen=seen)
    handler = _with_consolidation(base, groups, seen) if groups else base
    return analyse(path, _settings(), MockProvider(handler))


# --------------------------------------------------------------------------- 1. report wording


def test_block_references_take_the_case_of_their_preposition_and_method_words_are_russian(tmp_path):
    """Before (5Г-2): «В строка 49», «строка строка 190», «с строка 33», «G03», «DUPLICATE недопустим» in the report."""
    def findings(document):
        first, second = _block_with(document, "PM-1"), _block_with(document, "PM-2")
        return [_set_finding("Срок не согласован", "set_complete", "ambiguity",
                             [(first, "Платёж подтверждается одноразовым кодом из SMS")],
                             explanation=f"Правило из [{first}] не согласовано с {second}; см. строка [{first}] и группу G03. "
                                         "Вердикт DUPLICATE здесь недопустим.")]

    run = _review(tmp_path, findings)
    text = _published(run, "Срок не согласован").explanation
    first = run.document.block(_block_with(run.document, "PM-1")).location().split()[-1]
    second = run.document.block(_block_with(run.document, "PM-2")).location().split()[-1]
    assert f"Правило из строки {first} не согласовано со строкой {second}" in text
    assert f"см. строка {first} " in text and "строка строка" not in text
    assert "группу похожих кандидатов" in text and "G03" not in text
    assert "«дубликат»" in text and "DUPLICATE" not in text


# --------------------------------------------------------------------------- 2. repeats across places


def test_code_never_merges_items_about_different_requirements_on_the_models_word():
    """Distinct obligations stay apart; a set-level item may be merged with a neighbouring place (or any place in the
    dedicated repeat check)."""
    places = {"B001": (1, "S1"), "B002": (2, "S1"), "B003": (3, "S1"), "B009": (9, "S1"), "B020": (20, "S2")}
    pm1 = _span_finding("А", ["B001"], ["REQ-001"])
    pm2 = _span_finding("Б", ["B002"], ["REQ-002"])
    both = _span_finding("В", ["B001", "B002"], ["REQ-001", "REQ-002"])
    table = _span_finding("Г", ["B003"])  # about a table row, not tied to a requirement
    far_table = _span_finding("Д", ["B020"])
    assert not near_places(pm1, pm2, places) and not near_places(pm1, pm2, places, any_distance=True)
    assert near_places(pm2, both, places)  # a common requirement
    assert near_places(table, pm2, places)  # a neighbouring place of one section
    assert not near_places(far_table, pm2, places) and near_places(far_table, pm2, places, any_distance=True)


def _three(document):
    pm1, pm2, pm3 = (_block_with(document, label) for label in ("PM-1", "PM-2", "PM-3"))
    return [
        _set_finding("Срок кода и подтверждение не согласованы", "set_consistent", "inconsistency",
                     [(pm1, "Платёж подтверждается одноразовым кодом из SMS"), (pm2, "Одноразовый код действует 3 минуты")]),
        _set_finding("Не сказано, что происходит после истечения кода", "set_complete", "incomplete",
                     [(pm2, "после чего отклоняется")]),
        _set_finding("Лимит карты не определён", "set_complete", "ambiguity",
                     [(pm3, "сумма превышает лимит карты")]),
    ]


A, B, C = ("Срок кода и подтверждение не согласованы", "Не сказано, что происходит после истечения кода",
           "Лимит карты не определён")


def test_repeat_check_merges_the_same_problem_found_at_different_places_keeping_all_evidence(tmp_path):
    """Before (5Г-2): the same problem accepted by two passes at different places was published twice."""
    seen: dict = {}
    run = _review(tmp_path, _three, groups=lambda ids, prompt: [
        {"keep": ids[B], "same": [ids[A]], "reasoning": "Оба замечания закрываются одним правилом об истечении кода."}],
        seen=seen)
    assert "<items>" in seen["consolidate"] and "<document>" not in seen["consolidate"]
    kept, merged = _published(run, B), _rejected(run, A)
    assert merged is not None and merged.duplicate and merged.semantic.verdict is SemanticVerdict.DUPLICATE
    assert merged.semantic.method == "llm_consolidate" and _published(run, A) is None
    assert {span.quote for span in merged.verified_spans} <= {span.quote for span in kept.verified_spans}
    assert set(merged.requirement_ids) <= set(kept.requirement_ids)  # the obligations stay linked to the kept item
    assert [item.title for item in kept.merged] == [A]
    note = " ".join(merged.verification_notes)
    assert f"та же проблема, что в замечании {kept.id}" in note and not re.search(r"\bC\d{2}\b", note)
    record = next(record for record in run.passes if record.id == "consolidate")
    assert record.status is PassStatus.DONE and record.units_checked == 3
    markdown = render_markdown(run)
    row = next(line for line in markdown.splitlines() if line.startswith(f"| {merged.id} |"))
    assert f"та же проблема, что в замечании {kept.id}" in row
    assert f"«{A}»" in markdown.split(f"### {kept.id}", 1)[1].split("\n### ", 1)[0]  # shown under the kept item


def test_repeat_check_refuses_to_merge_items_about_different_requirements(tmp_path):
    run = _review(tmp_path, _three, groups=lambda ids, prompt: [
        {"keep": ids[C], "same": [ids[B]], "reasoning": "Оба замечания про отклонение платежа."}])
    assert _published(run, B) is not None and _published(run, C) is not None
    record = next(record for record in run.passes if record.id == "consolidate")
    assert any("Не объединено по решению программы: 1" in note for note in record.notes)


def test_repeat_check_keeps_the_defect_when_the_model_prefers_the_question(tmp_path):
    def critic(prompt):
        return {A: {"verdict": "REQUIRES_CLARIFICATION", "category": "question", "impact": {"blocks_testing": True},
                    "owner_question": {"question": "Что происходит с платежом после истечения кода?"}},
                B: {"impact": {"blocks_testing": True}}}

    run = _review(tmp_path, _three, critic=critic, groups=lambda ids, prompt: [
        {"keep": ids[A], "same": [ids[B]], "reasoning": "Это один и тот же пробел про истечение кода."}])
    kept = _published(run, B)
    assert kept is not None and kept.category is Category.DEFECT and _rejected(run, A).duplicate
    assert kept.owner_question is not None and "истечения кода" in kept.owner_question.question  # the question is kept


def test_a_failed_repeat_check_merges_nothing_and_is_disclosed(tmp_path):
    run = _review(tmp_path, _three, groups=lambda ids, prompt: errors.LLMOutputError("bad", "Ответ не прошёл схему."))
    assert all(_published(run, title) is not None for title in (A, B, C))
    record = next(record for record in run.passes if record.id == "consolidate")
    # the check did not run, so the run is not declared complete
    assert record.status is PassStatus.FAILED and run.passport.status == "INCOMPLETE"


def test_deterministic_duplicate_names_the_item_it_was_merged_into(tmp_path):
    """Before (5Г-2): a merged candidate's note said «уже учтено в опубликованном» even when that item was rejected."""
    def findings(document):
        pm1 = _block_with(document, "PM-1")
        same = [(pm1, "Платёж подтверждается одноразовым кодом из SMS")]
        return [_set_finding("Канал кода не определён", "set_complete", "ambiguity", same),
                _set_finding("Канал доставки кода не задан", "set_complete", "ambiguity", same)]

    run = _review(tmp_path, findings)
    published = [finding for finding in run.findings if finding.title.startswith("Канал")]
    dropped = [finding for finding in run.rejected_findings if finding.title.startswith("Канал")]
    assert len(published) == 1 and len(dropped) == 1
    assert f"Объединён с {published[0].id} (опубликовано)." in dropped[0].verification_notes

    refuted = _review(tmp_path, findings, critic=lambda prompt: {
        title: {"verdict": "INSUFFICIENT_EVIDENCE", "reasoning": "Строка PM-1 называет канал: SMS."}
        for title in ("Канал кода не определён", "Канал доставки кода не задан")})
    dropped = [finding for finding in refuted.rejected_findings if finding.duplicate]
    assert dropped and any("(отклонено, причина указана у него)" in note for note in dropped[0].verification_notes)


# --------------------------------------------------------------------------- 3. refutations need the document's words


def test_refutation_by_interpretation_becomes_an_owner_question(tmp_path):
    """Before (5Г-2): the critic rejected candidates as «obviously» covered although the document said nothing."""
    def critic(prompt):
        return {C: {"verdict": "INSUFFICIENT_EVIDENCE", "residual_ambiguity": True,
                    "reasoning": "Видимо, имеется в виду лимит карты из процессинга, но в тексте это не сказано.",
                    "impact": {"blocks_testing": True},
                    "owner_question": {"question": "Какой лимит карты сравнивается с суммой платежа?",
                                       "options": ["Дневной", "Разовый"]}},
                B: {"verdict": "INSUFFICIENT_EVIDENCE", "residual_ambiguity": False,
                    "reasoning": "Строка PM-2 прямо говорит: после истечения код отклоняется."}}

    run = _review(tmp_path, _three, critic=critic)
    question = _published(run, C)
    assert question is not None and question.category is Category.QUESTION
    assert question.semantic.verdict is SemanticVerdict.REQUIRES_CLARIFICATION
    assert question.semantic.reasoning.startswith(RESIDUAL_NOTE)
    assert question.owner_question.question == "Какой лимит карты сравнивается с суммой платежа?"
    assert question.severity is Severity.MAJOR  # graded from the impact the critic gave
    refuted = _rejected(run, B)
    assert refuted is not None and refuted.semantic.verdict is SemanticVerdict.INSUFFICIENT_EVIDENCE


def test_critic_method_requires_document_text_for_a_refutation(tmp_path):
    seen: dict = {}
    _review(tmp_path, _three, seen=seen)
    method = seen["critic_01"]
    assert "residual_ambiguity" in method and "obvious" in method.lower()


# --------------------------------------------------------------------------- 4. explicit scope records


CHECKLIST = ("# Требования\n\n* **FR-1.** Платёж проводится после подтверждения кодом.\n\n"
             "Оплата → проверка лимита → списание → уведомление клиента.\n\n## Ревью\n\n"
             "| Проверка | Создано | Примечания |\n| --- | --- | --- |\n"
             "| Реализация предусматривает схему отката решений | Да / Нет / Не требуется | При невозможности отката — скрытие |\n"
             "| Проверены требования информационной безопасности | Да / Нет / Не требуется | |\n")


def _scope_run(tmp_path, answer_scope, seen, findings=None):
    path, document = _doc(tmp_path, CHECKLIST)
    requirement = _block_with(document, "FR-1")
    rows = [block.id for block in document.blocks if block.kind.value == "table_row"]
    flow = _block_with(document, "→")
    base = scripted(document, seen=seen)

    def handler(stage, system, prompt):
        if stage == "extract":
            return {"requirements": [{"block_ids": [requirement], "original_id": "FR-1", "kind": "functional",
                                      "statement": "Платёж проводится после подтверждения кодом."}],
                    "other_blocks": [*({"block_id": row, "role": "template_placeholder"} for row in rows),
                                     {"block_id": flow, "role": "context"}]}
        answer = base(stage, system, prompt)
        if stage == "set_review":
            answer["scope_items"] = answer_scope(rows, flow)
            answer["findings"] = findings(rows) if findings else []
        return answer
    return analyse(path, _settings(), MockProvider(handler)), document, rows, flow


def test_every_scope_place_gets_an_explicit_applicability_and_assessment_record(tmp_path):
    """Before (5Г-2): checklist items and flows given to the completeness pass left no record of being assessed."""
    seen: dict = {}
    run, document, rows, flow = _scope_run(tmp_path, lambda rows, flow: [
        {"block_id": rows[0], "applicable": "yes", "status": "gap", "note": "Отката решения в документе нет."},
        {"block_id": rows[1], "applicable": "no", "status": "not_needed", "note": "Документ не меняет доступы."}], seen)
    listed = seen["set_review"].split("<scope_items>", 1)[1].split("</scope_items>", 1)[0]
    assert all(f"[{block}]" in listed for block in [*rows, flow])
    checks = {check.block_id: check for check in run.scope_checks}
    assert set(checks) == {*rows, flow}
    assert (checks[rows[0]].applicable, checks[rows[0]].status) == ("yes", "gap")
    assert (checks[rows[1]].applicable, checks[rows[1]].status) == ("no", "not_needed")
    assert (checks[flow].applicable, checks[flow].status) == ("unclear", "not_answered")  # never shown as assessed
    record = next(record for record in run.passes if record.id == "set_review")
    assert any("без оценки" in item for item in record.unconfirmed)
    # a needed, uncovered item with no finding of its own becomes an omission candidate quoting the item itself
    gap = next(finding for finding in run.findings if finding.title.startswith("Тема пункта не раскрыта"))
    assert gap.type is FindingType.OMISSION and gap.verified_spans[0].block_id == rows[0]
    assert "Реализация предусматривает схему отката решений" in gap.verified_spans[0].quote
    assert checks[rows[0]].finding_ids == [gap.id] and checks[rows[0]].outcome == "gap_confirmed"
    markdown = render_markdown(run)
    # stage 5Е: the pass's first answer and the outcome after every check are separate columns
    assert ("| Место | Пункт или процесс | Тема для объёма | Первичная оценка прохода | Обоснование прохода | "
            "Итог после проверки |") in markdown
    assert f"**пробел подтверждён**: {gap.id}" in markdown and "**без оценки прохода**" in markdown


def test_a_gap_already_reported_by_the_model_is_not_reported_twice(tmp_path):
    def scope(rows, flow):
        return [{"block_id": rows[0], "applicable": "yes", "status": "gap", "note": "Отката нет."}]

    def own(rows):
        return [_set_finding("Не описан откат решения", "set_complete", "omission",
                             [(rows[0], "Реализация предусматривает схему отката решений")])]

    run, _, rows, _ = _scope_run(tmp_path, scope, {}, findings=own)
    assert not any(finding.title.startswith("Тема пункта не раскрыта") for finding in run.findings)
    reported = _published(run, "Не описан откат решения")
    assert reported is not None and next(check for check in run.scope_checks
                                         if check.block_id == rows[0]).finding_ids == [reported.id]


# --------------------------------------------------------------------------- 5. pair follow-up


def _pairs(prompt):
    listed = prompt.split("\n<pairs_to_examine>\n", 1)[1].split("\n</pairs_to_examine>", 1)[0]
    return re.findall(r"^(REQ-\d+)[^↔\n]*↔ (REQ-\d+)", listed, re.M)


def _logic_run(tmp_path, first_answers: int, followup=None):
    path, document = _doc(tmp_path, RULES)
    seen: dict = {}
    base = scripted(document, seen=seen)

    def handler(stage, system, prompt):
        answer = base(stage, system, prompt)
        if stage == "set_logic":
            answer["pairs"] = [{"first": a, "second": b, "relation": "consistent", "reasoning": "Разные группы клиентов."}
                               for a, b in _pairs(prompt)[:first_answers]]
        if stage == "set_logic_followup":
            if followup is not None:
                return followup(prompt)
            answer["pairs"] = [{"first": a, "second": b, "relation": "consistent", "reasoning": "Разные группы клиентов."}
                               for a, b in _pairs(prompt)]
        return answer
    return analyse(path, _settings(), MockProvider(handler)), seen


def test_pairs_left_unanswered_are_asked_once_more_and_counted(tmp_path):
    """Before (5Г-2): 53 of 60 listed pairs got no answer and stayed unexamined."""
    run, seen = _logic_run(tmp_path, first_answers=10)
    assert len(_pairs(seen["set_logic_followup"])) == 36 - 10  # only the pairs the first answer skipped
    logic = next(record for record in run.passes if record.id == "set_logic")
    assert logic.units_checked == 36 and logic.status is PassStatus.DONE
    assert any("Пар без ответа в первом запросе: 26; дозапрос подтвердил ещё 26." in note for note in logic.notes)


def test_no_follow_up_when_every_pair_was_answered(tmp_path):
    run, seen = _logic_run(tmp_path, first_answers=36)
    assert "set_logic_followup" not in seen


def test_a_failed_follow_up_keeps_the_first_answer_and_discloses_the_rest(tmp_path):
    def fail(prompt):
        raise errors.LLMOutputError("bad", "Ответ не прошёл схему.")

    run, seen = _logic_run(tmp_path, first_answers=10, followup=fail)
    logic = next(record for record in run.passes if record.id == "set_logic")
    assert logic.units_checked == 10 and sum(item.startswith("пара ") for item in logic.unconfirmed) == 26
    assert any("Дозапрос по 26 парам без ответа не выполнен" in note for note in logic.notes)
    row = next(line for line in render_markdown(run).splitlines() if line.startswith(f"| {logic.title}"))
    assert "выполнен частично" in row  # the pass is never shown as fully done
    assert run.passport.status == "COMPLETED"


# --------------------------------------------------------------------------- 6. severity by business consequence


def test_a_consequence_only_at_a_boundary_is_not_critical():
    """Before (5Г-2): a rule that misbehaves only at an exact threshold value was critical like a broken main flow.
    Stage 5Е keeps that for a consequence that is only untestable, but no longer for serious harm (see test_stage_5e)."""
    edge = _proven({"blocks_testing": True, "customer_or_money_impact": True, "core_business_flow": True,
                    "boundary_only": True})
    assign_severity(edge)
    assert edge.severity is Severity.MAJOR and "редком крайнем случае" in edge.severity_basis
    # stage 5М: «only untestable» is no longer critical by itself — the blocker has to block implementation too and be
    # shown at two places of the document; with that, and no boundary restriction, the same consequence is critical
    control = _proven({"blocks_testing": True, "customer_or_money_impact": True, "core_business_flow": True}, places=2)
    assign_severity(control)
    assert control.severity is Severity.MAJOR and "не показано самим документом" in control.severity_basis
    blocked = _proven({"conflicting_obligations": True, "blocks_testing": True, "customer_or_money_impact": True,
                       "core_business_flow": True}, places=2, conflict=True)  # stage 5П: a conflict, not a gap
    assign_severity(blocked)
    assert blocked.severity is Severity.CRITICAL


def test_metadata_or_configuration_values_without_harm_are_minor():
    """Before (5Г-2): a placeholder environment address in the document was graded like a behavioural defect."""
    config = _proven({"blocks_testing": True, "non_behavioural": True})
    assign_severity(config)
    assert config.severity is Severity.MINOR
    harmful = _proven({"blocks_testing": True, "non_behavioural": True, "customer_or_money_impact": True})
    assign_severity(harmful)
    assert harmful.severity is Severity.MAJOR  # harm to the customer or money is never minor


# --------------------------------------------------------------------------- 7. decision queue


def test_every_published_defect_is_in_the_decision_queue_ordered_by_consequence():
    """Before (5Г-2): defects without an owner question were missing from the queue."""
    edge = _span_finding("Граничный случай", ["B010"], impact={"blocks_testing": True, "boundary_only": True})
    core = _span_finding("Основной сценарий", ["B020"], impact={"blocks_testing": True, "core_business_flow": True,
                                                                "customer_or_money_impact": True})
    minor = _span_finding("Оформление", ["B030"], severity=Severity.MINOR, impact={"local_wording_only": True})
    for number, finding in enumerate([edge, core, minor], start=1):
        finding.id = f"F-{number:03d}"
    queue = decision_queue([edge, core, minor])
    assert [entry[0].id for entry in queue] == ["F-002", "F-001", "F-003"]


def test_queue_entry_without_a_question_says_what_to_fix(tmp_path):
    run = _review(tmp_path, _three)
    markdown = render_markdown(run)
    queue = markdown.split("## Очередь решений", 1)[1] if "## Очередь решений" in markdown else markdown
    assert all(f"Исправить: {title}" in queue for title in (A, B, C))


def test_every_interface_aspect_has_a_russian_label():
    assert set(ASPECT_RU) == set(Aspect) and ASPECT_RU[Aspect.PRECONDITIONS] == "предусловия бизнес-правил"
