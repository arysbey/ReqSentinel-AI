"""Stage 5E regressions: refuted parts of a claim are not published, the scope table agrees with the final verdicts,
an edge condition does not lower serious harm, merged duplicates are told apart from rejections, and partial overlaps are
resolved without merging distinct obligations. Documents and model answers are synthetic and independent of the
official document; nothing reaches the network.
"""
from __future__ import annotations

import re

from reqsentinel.llm.mock import MockProvider
from reqsentinel.models import AnalysisRun, Category, FindingType, Severity
from reqsentinel.pipeline.decide import consequence_weight
from reqsentinel.pipeline.run import analyse
from reqsentinel.pipeline.severity import assign_severity
from reqsentinel.report.markdown import render_markdown
from reqsentinel.report.view import build_view

from .conftest import critic_candidates, supporting_critic
from .test_milestone2 import _block_with, _set_finding, _settings, scripted
from .test_stage_5d import CHECKLIST, A, B, C, _three
from .test_stage_e import _doc, _proven, _published, _rejected

# --------------------------------------------------------------------------- helpers


class _Places(dict):
    """Place id by any fragment of the place's description (the prompt shows a shortened description)."""

    def __init__(self, found):
        super().__init__((item.strip(), pid) for pid, item in found)

    def __missing__(self, fragment):
        return next(pid for item, pid in self.items() if fragment in item)


def _consolidating(base, answer, seen):
    """Wraps a scripted handler: the repeat check answers `answer(ids, places, prompt)`; ids = {title: candidate id},
    places = {checklist item text: place id}, both read from its prompt. An overlap written with a `remainder` (5Е form)
    is answered in the 5Ж protocol: a compact decision (`whole` false) and, in the separate restatement request, the
    remainder as the item's restatement; `remainder: None` means `whole` true."""
    remainders: dict = {}

    def handler(stage, system, prompt):
        if stage == "consolidate":
            seen.setdefault(stage, prompt)
            ids = dict((title.strip(), cid) for cid, title in re.findall(r"^\[(C\d+)\] \w+ \| ([^|]+?) \|", prompt, re.M))
            places = _Places(re.findall(r"^\[(S\d+)\] [^|\n]+\| ([^|\n]+?) \|", prompt, re.M))
            decided = {"groups": [], "overlaps": [], "scope_links": [], **answer(ids, places, prompt)}
            for overlap in decided["overlaps"]:
                if "whole" not in overlap:
                    remainder = overlap.pop("remainder", None)
                    overlap["whole"] = remainder is None
                    if remainder is not None:
                        remainders[overlap["item"]] = remainder
            return decided
        if stage.startswith("consolidate_restate"):
            seen.setdefault(stage, prompt)
            asked = re.findall(r"^\[(C\d+)\] \w+ \| title:", prompt, re.M)
            return {"items": [{"item": cid, "restatement": remainders[cid]} for cid in asked if cid in remainders]}
        return base(stage, system, prompt)
    return handler


def _review(tmp_path, findings, critic=None, answer=None, seen=None):
    path, document = _doc(tmp_path)
    seen = seen if seen is not None else {}
    base = scripted(document, set_answers={"set_review": {"findings": findings(document)}},
                    critic=lambda prompt: supporting_critic(prompt, critic(prompt) if critic else None), seen=seen)
    handler = _consolidating(base, answer, seen) if answer else base
    return analyse(path, _settings(), MockProvider(handler))


def _row(markdown: str, finding_id: str) -> str:
    return next(line for line in markdown.splitlines() if line.startswith(f"| {finding_id} |"))


def _section(markdown: str, heading: str) -> str:
    return markdown.split(heading, 1)[1].split("\n### ", 1)[0].split("\n## ", 1)[0]


# --------------------------------------------------------------------------- 1. refuted parts are not published

WRONG = "Код приходит по e-mail, а не по SMS"
EXPIRY = ("Не указано, что происходит с платежом после истечения кода. " + WRONG
          + ", поэтому подтверждение невозможно проверить.")
KEPT = "Не указано, что происходит с платежом после истечения кода."
# Stage 5З: a restated title is accepted only as a deletion of the current title or claim (the 5Е fixture paraphrased
# it as «Исход платежа после истечения кода не определён»; see test_stage_5z for what happens to a paraphrase).
NARROWED_TITLE = "Истечение кода не определено"


def _expiry(document):
    pm1, pm2 = _block_with(document, "PM-1"), _block_with(document, "PM-2")
    return [_set_finding("Истечение кода и канал SMS не определены", "set_complete", "incomplete",
                         [(pm1, "Платёж подтверждается одноразовым кодом из SMS"), (pm2, "после чего отклоняется")],
                         explanation=EXPIRY)]


def test_the_critic_narrows_a_claim_whose_part_the_document_refutes(tmp_path):
    """Before (5Д): an accepted finding kept a subclaim the critic itself had refuted (a wrong channel, a false source)."""
    seen: dict = {}
    run = _review(tmp_path, _expiry, seen=seen, critic=lambda prompt: {
        "Истечение кода и канал SMS не определены": {
            "reasoning": "Часть про e-mail опровергнута: PM-1 называет SMS. Исход платежа после истечения кода не задан.",
            "impact": {"blocks_testing": True},
            "restatement": {"title": NARROWED_TITLE, "explanation": KEPT}}})
    assert "consequence: Последствие." in seen["critic_01"]  # the critic sees the consequence it may have to restate
    assert "restatement" in seen["critic_01"]
    finding = _published(run, NARROWED_TITLE)
    assert finding is not None and finding.explanation == KEPT
    assert finding.original_wording is not None and finding.original_wording.explanation == EXPIRY
    assert finding.original_wording.title == "Истечение кода и канал SMS не определены"
    assert finding.original_wording.narrowed_by == ["критик"]
    assert any("Формулировка сокращена" in note for note in finding.verification_notes)
    markdown = render_markdown(run)
    assert WRONG not in markdown and "Истечение кода и канал SMS не определены" not in markdown
    assert KEPT in markdown
    # the audit trail keeps the original wording in the JSON result
    restored = AnalysisRun.model_validate_json(run.model_dump_json())
    assert _published(restored, finding.title).original_wording.explanation == EXPIRY


def test_a_restatement_that_adds_text_is_ignored(tmp_path):
    longer = EXPIRY + " " + "Кроме того, не определены повторная отправка, блокировка карты и лимиты попыток. " * 4
    run = _review(tmp_path, _expiry, critic=lambda prompt: {
        "Истечение кода и канал SMS не определены": {"impact": {"blocks_testing": True},
                                                     "restatement": {"title": "Новое", "explanation": longer}}})
    finding = _published(run, "Истечение кода и канал SMS не определены")
    assert finding is not None and finding.explanation == EXPIRY and finding.original_wording is None


def test_a_restatement_never_rewrites_a_rejected_candidate(tmp_path):
    run = _review(tmp_path, _expiry, critic=lambda prompt: {
        "Истечение кода и канал SMS не определены": {
            "verdict": "INSUFFICIENT_EVIDENCE", "reasoning": "PM-2 говорит, что платёж отклоняется.",
            "restatement": {"title": "Другое", "explanation": KEPT}}})
    rejected = _rejected(run, "Истечение кода и канал SMS не определены")
    assert rejected is not None and rejected.original_wording is None and rejected.explanation == EXPIRY


# --------------------------------------------------------------------------- 2. scope table agrees with the verdicts


def _scope_run(tmp_path, answer_scope, critic=None, findings=None, answer=None):
    path, document = _doc(tmp_path, CHECKLIST)
    requirement = _block_with(document, "FR-1")
    rows = [block.id for block in document.blocks if block.kind.value == "table_row"]
    flow = _block_with(document, "→")
    seen: dict = {}
    base = scripted(document, seen=seen, critic=lambda prompt: supporting_critic(prompt, critic(prompt) if critic else None))
    if answer:
        base = _consolidating(base, answer, seen)

    def handler(stage, system, prompt):
        if stage == "extract":
            return {"requirements": [{"block_ids": [requirement], "original_id": "FR-1", "kind": "functional",
                                      "statement": "Платёж проводится после подтверждения кодом."}],
                    "other_blocks": [*({"block_id": row, "role": "template_placeholder"} for row in rows),
                                     {"block_id": flow, "role": "context"}]}
        result = base(stage, system, prompt)
        if stage == "set_review":
            result["scope_items"] = answer_scope(rows, flow)
            result["findings"] = findings(document) if findings else []
        return result
    return analyse(path, _settings(), MockProvider(handler)), rows, flow, seen


GAP_TITLE = re.compile(r"^Тема пункта не раскрыта")


def test_a_gap_the_critic_rejects_is_not_shown_as_a_gap(tmp_path):
    """Before (5Д): checklist gaps the critic rejected (the marks are template state) still read «пробел» in the table."""
    def critic(prompt):
        return {heading: {"verdict": "INSUFFICIENT_EVIDENCE", "reasoning": "Отметки не проставлены — это состояние шаблона."}
                for _, heading in critic_candidates(prompt) if GAP_TITLE.match(heading)}

    run, rows, _, _ = _scope_run(tmp_path, lambda rows, flow: [
        {"block_id": rows[0], "applicable": "yes", "status": "gap", "note": "Отката решения в документе нет."}], critic)
    rejected = next(finding for finding in run.rejected_findings if GAP_TITLE.match(finding.title))
    check = next(check for check in run.scope_checks if check.block_id == rows[0])
    assert check.finding_ids == [] and check.rejected_ids == [rejected.id] and check.outcome == "gap_refuted"
    row = next(line for line in render_markdown(run).splitlines() if "Реализация предусматривает схему отката" in line
               and line.startswith("| строка"))
    assert f"пробел не подтверждён проверкой: {rejected.id}" in row and "**пробел" not in row


def test_a_place_the_pass_called_covered_but_a_published_item_says_is_missing_is_not_covered(tmp_path):
    """Before (5Д): the table said «раскрыта» for a topic a published finding said was missing; the repeat check now
    links accepted items to the scope places whose topic they concern."""
    def own(document):
        requirement = _block_with(document, "FR-1")
        return [_set_finding("Не заданы требования безопасности к коду подтверждения", "set_complete", "omission",
                             [(requirement, "Платёж проводится после подтверждения кодом")])]

    run, rows, _, seen = _scope_run(
        tmp_path, lambda rows, flow: [
            {"block_id": rows[1], "applicable": "yes", "status": "covered", "note": "Тема раскрыта в FR-1."}],
        findings=own,
        answer=lambda ids, places, prompt: {"scope_links": [
            {"place": places["Проверены требования информационной безопасности"],
             "items": [ids["Не заданы требования безопасности к коду подтверждения"]]}]})
    assert "<places>" in seen["consolidate"] and "первичная оценка прохода полноты" in seen["consolidate"]
    linked = _published(run, "Не заданы требования безопасности к коду подтверждения")
    check = next(check for check in run.scope_checks if check.block_id == rows[1])
    assert check.finding_ids == [linked.id] and check.outcome == "covered_with_findings"
    assert f"раскрыта не полностью: {linked.id}" in render_markdown(run)


def _one(document):
    return [_set_finding("Не задан канал кода", "set_complete", "omission",
                         [(_block_with(document, "FR-1"), "Платёж проводится после подтверждения кодом")])]


def test_a_single_item_is_still_checked_against_the_scope_places(tmp_path):
    run, rows, _, seen = _scope_run(
        tmp_path, lambda rows, flow: [
            {"block_id": rows[1], "applicable": "yes", "status": "covered", "note": "Раскрыта."}],
        findings=_one, answer=lambda ids, places, prompt: {"scope_links": [
            {"place": places["Проверены требования информационной безопасности"], "items": [ids["Не задан канал кода"]]}]})
    assert "consolidate" in seen
    assert next(check for check in run.scope_checks if check.block_id == rows[1]).outcome == "covered_with_findings"


def test_a_scope_link_to_an_unknown_place_or_item_is_ignored(tmp_path):
    run, rows, _, seen = _scope_run(
        tmp_path, lambda rows, flow: [
            {"block_id": rows[1], "applicable": "yes", "status": "covered", "note": "Раскрыта."}],
        findings=_one, answer=lambda ids, places, prompt: {"scope_links": [{"place": "S99", "items": ["C01"]},
                                                            {"place": "S01", "items": ["C77"]}]})
    assert "consolidate" in seen and all(check.finding_ids == [] for check in run.scope_checks)
    assert next(check for check in run.scope_checks if check.block_id == rows[1]).outcome == "covered"


# --------------------------------------------------------------------------- 3. an edge condition and serious harm


def test_an_edge_condition_does_not_lower_serious_harm():
    """Before (5Д): a conflict that sends a customer the wrong amount was major because it 'occurs only at a threshold'."""
    serious = _proven({"conflicting_obligations": True, "customer_or_money_impact": True, "core_business_flow": True,
                       "boundary_only": True}, places=2)
    serious.type = FindingType.CONTRADICTION  # stage 5Н: a conflict is critical as a conflict, not by its flags alone
    assign_severity(serious)
    assert serious.severity is Severity.CRITICAL
    untestable = _proven({"blocks_testing": True, "customer_or_money_impact": True, "core_business_flow": True,
                          "boundary_only": True})
    assign_severity(untestable)
    assert untestable.severity is Severity.MAJOR  # harm that is only untestable at a rare edge stays major
    no_harm = _proven({"conflicting_obligations": True, "core_business_flow": True, "boundary_only": True})
    assign_severity(no_harm)
    assert no_harm.severity is Severity.MAJOR  # no customer or money impact: never critical
    off_core = _proven({"conflicting_obligations": True, "customer_or_money_impact": True, "boundary_only": True})
    assign_severity(off_core)
    assert off_core.severity is Severity.MAJOR  # not the main scenario
    assert consequence_weight(serious) > consequence_weight(untestable)


def test_the_critic_method_counts_a_routine_boundary_as_the_core_flow(tmp_path):
    seen: dict = {}
    _review(tmp_path, _expiry, seen=seen)
    method = seen["critic_01"]
    assert "rare edge inputs that ordinary use seldom reaches" in method
    assert "the threshold crossing the feature exists for) is not boundary_only" in method


# --------------------------------------------------------------------------- 4. merged duplicates are not rejections


def test_merged_duplicates_are_counted_and_listed_apart_from_rejections(tmp_path):
    """Before (5Д): «отклонено 45» included about thirty candidates that were merged into published findings."""
    run = _review(tmp_path, _three, answer=lambda ids, places, prompt: {"groups": [
        {"keep": ids[B], "same": [ids[A]], "reasoning": "Оба закрываются одним правилом об истечении кода."}]})
    kept, merged = _published(run, B), _rejected(run, A)
    assert merged.duplicate
    assert (run.summary.candidates_merged, run.summary.candidates_rejected) == (1, 0)
    assert run.summary.candidates_total == len(run.findings) + 1
    markdown = render_markdown(run)
    assert "## Приложение Г. Отклонённые кандидаты и объединённые повторы" in markdown
    assert "Отклонено проверкой: 0 (Г.1). Объединено как повторы: 1 (Г.2)" in markdown
    assert "Отклонённых кандидатов нет." in _section(markdown, "### Г.1. Отклонённые проверкой")
    assert f"| {kept.id} (опубликовано) |" in _row(_section(markdown, "### Г.2. Повторы"), merged.id)
    assert "объединено повторов: 1" in markdown
    view = build_view(run)
    appendix = next(section for section in view.sections if section.anchor == "app-d")
    assert appendix.title == "Приложение Г. Отклонённые кандидаты и объединённые повторы"
    tables = [block for block in appendix.blocks if hasattr(block, "rows")]
    assert len(tables) == 1 and tables[0].rows[0][3] == f"{kept.id} (опубликовано)"


def test_a_rejected_candidate_stays_in_the_rejection_list(tmp_path):
    run = _review(tmp_path, _three, critic=lambda prompt: {
        C: {"verdict": "INSUFFICIENT_EVIDENCE", "residual_ambiguity": False,
            "reasoning": "PM-3 задаёт отклонение при превышении лимита; это не неопределённость."}})
    rejected = _rejected(run, C)
    assert rejected is not None and not rejected.duplicate
    assert (run.summary.candidates_rejected, run.summary.candidates_merged) == (1, 0)
    markdown = render_markdown(run)
    assert rejected.id in _section(markdown, "### Г.1. Отклонённые проверкой")
    assert "Объединённых повторов нет." in _section(markdown, "### Г.2. Повторы")


# --------------------------------------------------------------------------- 5. partial overlaps

DISTINCT = "Не сказано, с какого момента считаются 3 минуты."
DISTINCT_TITLE = "Срок кода не согласован"  # a deletion of the title (5Е fixture: «Начало срока действия кода не определено»)
COMBINED = DISTINCT[:-1] + ", и не сказано, что происходит с платежом после истечения кода."


def _three_full(document):
    """`_three`, with a first item whose own wording states both its distinct part and the part the second item states
    (a restatement may only keep what the original says: stage 5Ж)."""
    items = _three(document)
    items[0]["explanation"] = COMBINED
    return items



def test_an_item_that_repeats_part_of_another_keeps_only_its_distinct_part(tmp_path):
    """Before (5Д): items that shared part of their claim were both published in full (e.g. one problem restated inside
    a broader one)."""
    seen: dict = {}
    run = _review(tmp_path, _three_full, seen=seen, answer=lambda ids, places, prompt: {"overlaps": [
        {"item": ids[A], "covered_by": [ids[B]], "reasoning": "Исход после истечения кода описан во втором замечании.",
         "remainder": {"title": DISTINCT_TITLE, "explanation": DISTINCT,
                       "removed": ["не сказано, что происходит с платежом после истечения кода"]}}]})
    narrowed, cover = _published(run, DISTINCT_TITLE), _published(run, B)
    assert narrowed is not None and cover is not None and narrowed.explanation == DISTINCT
    assert "covered_by" in seen["consolidate_restate"] and "<document>" not in seen["consolidate_restate"]
    assert narrowed.original_wording.title == A and narrowed.original_wording.narrowed_by == ["проверка повторов"]
    note = " ".join(narrowed.verification_notes)
    assert f"общая часть с замечаниями {cover.id} описана там" in note
    record = next(record for record in run.passes if record.id == "consolidate")
    assert any("сокращено до отличающейся части — 1" in item for item in record.notes)


def test_an_item_wholly_stated_by_another_is_merged_into_it(tmp_path):
    run = _review(tmp_path, _three, answer=lambda ids, places, prompt: {"overlaps": [
        {"item": ids[A], "covered_by": [ids[B]], "remainder": None,
         "reasoning": "Всё, что сказано о сроке кода, уже есть во втором замечании."}]})
    kept, merged = _published(run, B), _rejected(run, A)
    assert merged is not None and merged.duplicate and _published(run, A) is None
    assert {span.quote for span in merged.verified_spans} <= {span.quote for span in kept.verified_spans}
    assert f"объединено с {kept.id}" in " ".join(merged.verification_notes)
    assert run.summary.candidates_merged == 1


def _three_of_one_kind(document):
    """`_three` with the last two items of one kind of defect: stage 5Р never lets a different kind cover an item, so the
    guard this test is about (different requirements) is reached only by items of the same kind."""
    items = _three(document)
    items[2]["type"] = items[1]["type"]
    return items


def test_an_overlap_never_merges_items_about_different_requirements(tmp_path):
    run = _review(tmp_path, _three_of_one_kind, answer=lambda ids, places, prompt: {"overlaps": [
        {"item": ids[C], "covered_by": [ids[B]], "remainder": None, "reasoning": "Оба про отклонение платежа."}]})
    assert _published(run, B) is not None and _published(run, C) is not None
    record = next(record for record in run.passes if record.id == "consolidate")
    assert any("Не объединено по решению программы: 1" in note for note in record.notes)


def test_an_overlap_never_folds_a_defect_into_a_question(tmp_path):
    def critic(prompt):
        return {B: {"verdict": "REQUIRES_CLARIFICATION", "category": "question", "impact": {"blocks_testing": True},
                    "owner_question": {"question": "Что происходит с платежом после истечения кода?"}}}

    run = _review(tmp_path, _three, critic=critic, answer=lambda ids, places, prompt: {"overlaps": [
        {"item": ids[A], "covered_by": [ids[B]], "remainder": None, "reasoning": "То же, что в вопросе."}]})
    defect = _published(run, A)
    assert defect is not None and defect.category is Category.DEFECT and _published(run, B) is not None
    record = next(record for record in run.passes if record.id == "consolidate")
    assert any("оставшееся замечание было бы слабее" in note for note in record.notes)


def test_a_shared_part_is_never_removed_from_both_items(tmp_path):
    run = _review(tmp_path, _three_full, answer=lambda ids, places, prompt: {"overlaps": [
        {"item": ids[A], "covered_by": [ids[B]], "reasoning": "Общая часть — истечение кода.",
         "remainder": {"title": DISTINCT_TITLE, "explanation": DISTINCT}},
        {"item": ids[B], "covered_by": [ids[A]], "reasoning": "Общая часть — истечение кода.",
         "remainder": {"title": "Повторная отправка кода не описана",
                       "explanation": "Не описана повторная отправка кода."}}]})
    cover = _published(run, B)
    assert cover is not None and cover.original_wording is None  # it states the shared part, so it stays whole
    assert _published(run, DISTINCT_TITLE) is not None
