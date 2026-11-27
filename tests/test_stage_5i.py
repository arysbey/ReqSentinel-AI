"""Stage 5И regressions (defects A–F of the 5З review): a part of a claim the critic did not support never makes the
item a confirmed defect, a critical one, a failed criterion, a confirmed scope gap, a critical readiness decision or a
confirmed evaluation prediction; narrowing stays a deletion that cannot change the claim; derived fields cannot reverse
it; impact facts given for a longer wording cannot keep a code-shortened item critical. Synthetic documents and model
answers only; nothing reaches the network.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from reqsentinel.models import (
    CONFIRMED,
    Assurance,
    Impact,
    OwnerQuestion,
    Readiness,
    SemanticCheck,
    SemanticVerdict,
    Severity,
    Status,
)
from reqsentinel.pipeline.consolidate import consolidate
from reqsentinel.pipeline.decide import scope_kind
from reqsentinel.pipeline.narrowing import (
    DISPUTED,
    PROGRAM_CUT,
    UNNAMED,
    _deletion_of,
    derivation,
    flag_disputed,
    flag_unconfirmed,
    narrow,
)
from reqsentinel.pipeline.severity import PARTIAL_CAP, STALE_CAP, assign_severity
from reqsentinel.pipeline.wire import WireOwnerQuestion, WireRestatement
from reqsentinel.report.markdown import PARTIAL_RU, _finding_card, render_markdown
from reqsentinel.report.view import build_view

from .test_stage_5e import EXPIRY, WRONG, _expiry, _review
from .test_stage_5zh import Script, _client, _document, _item
from .test_stage_e import _published

# stage 5М: critical needs both blockers stated by the critic and the item's own quotations at two places of the document
CRITICAL_FLAGS = {"blocks_implementation": True, "blocks_testing": True, "customer_or_money_impact": True,
                  "core_business_flow": True}
TITLE = "Истечение кода и канал SMS не определены"


def _run_eval():
    spec = importlib.util.spec_from_file_location("run_eval_5i", Path(__file__).parents[1] / "eval" / "run_eval.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _supported(finding, flags=CRITICAL_FLAGS, document=None):
    if document is not None:  # stage 5Н: an established, blocking materiality record with a quotation of the source
        from reqsentinel.models import Evidence, Materiality

        own = finding.evidence[0]
        finding.materiality = Materiality(
            obligation="Формат хранения значения поля", consequence="Без формата значение нельзя ни сохранить, ни проверить.",
            depends_on=[Evidence(block_id=own.block_id, claimed_quote=own.span.quote, verified=True, span=own.span)],
            blocking=True, disposition="confirmed_defect", established=True)
    finding.semantic = SemanticCheck(verdict=SemanticVerdict.SUPPORTED, method="llm_critic", reasoning="Подтверждено.")
    finding.impact_flags = Impact(**flags)
    assign_severity(finding)
    return finding


# --------------------------------------------------------------------------- the mixed critic case, end to end


def _mixed(tmp_path, restate: bool):
    """The critic supports the item and gives impact facts that make it critical; with `restate` it also says the
    e-mail part is refuted, in a restatement code cannot accept (a new proposition) nor cut (the «поэтому…» clause
    depends on it), so the refuted part stays inseparably in the text."""
    verdict = {"reasoning": "Часть про e-mail опровергнута: PM-1 называет SMS. Исход платежа после истечения кода не задан.",
               "impact": CRITICAL_FLAGS,
               # stage 5Н: the critic's materiality record; the dependent place is found in the source by its text
               "materiality": {"obligation": "Исход платежа после истечения кода",
                               "consequence": "Платёж с истёкшим кодом нельзя ни провести, ни отклонить по тексту документа.",
                               "depends_on": [{"block_id": "B999", "quote": "Платёж подтверждается одноразовым кодом из SMS"}],
                               "blocking": True, "disposition": "confirmed_defect"}}
    if restate:
        verdict["restatement"] = {"title": "Канал кода", "explanation": "Код приходит только на номер владельца карты.",
                                  "removed": [WRONG]}
    return _review(tmp_path, _expiry, critic=lambda prompt: {TITLE: verdict})


def test_control_without_a_refuted_part_the_same_item_is_a_confirmed_critical_defect(tmp_path):
    """The control for the next test: the same answer without the refuted part gives every confirming outcome, so the
    difference below is caused by the refuted part alone."""
    run = _mixed(tmp_path, restate=False)
    finding = _published(run, TITLE)
    # stage 5П: a gap or an ambiguity is at most major — only a demonstrated conflict is critical
    assert finding.assurance is Assurance.CRITIC_SUPPORTED and finding.severity is Severity.MAJOR
    assert scope_kind(finding) == "confirmed"
    assert run.readiness.verdict is Readiness.READY_WITH_CONDITIONS
    assert any("подтверждено существенных: 1" in reason for reason in run.readiness.reasons)
    statuses = {item.criterion: item.status for item in run.set_assessments if finding.id in item.finding_ids}
    assert statuses == {"set_complete": Status.FAIL}
    prediction = next(item for item in _run_eval().pipeline_prediction(run, "dev", "x")["predictions"]
                      if item["id"] == finding.id)
    assert prediction["confirmed"] is True and prediction["unconfirmed"] is False


def test_a_refuted_inseparable_part_establishes_nothing_confirmed_anywhere(tmp_path):
    """Before (5З): the refuted part was flagged in the card, yet the item stayed CRITIC_SUPPORTED and critical, failed
    its criterion, confirmed a gap and made the document not ready — the refuted part was the reason for all of it."""
    run = _mixed(tmp_path, restate=True)
    finding = _published(run, TITLE)
    assert finding is not None and finding.unconfirmed_parts == [WRONG]
    assert finding.explanation == EXPIRY and finding.evidence  # the supported part and its evidence are kept
    # A. not a confirmed defect, in the model and in every counter
    assert finding.assurance is Assurance.UNVERIFIED and finding.assurance not in CONFIRMED
    assert run.summary.defects_critic_supported == 0 and run.summary.defects_established == 0
    # B. not critical, and the basis says why
    assert finding.severity is not Severity.CRITICAL and PARTIAL_CAP in finding.severity_basis
    # the criterion does not fail on it
    statuses = {item.criterion: item.status for item in run.set_assessments if finding.id in item.finding_ids}
    assert statuses == {"set_complete": Status.UNCERTAIN}
    # no confirmed scope gap
    assert scope_kind(finding) == "unverified"
    # no critical readiness decision; the reason names the item as partly unconfirmed, not as unchecked
    assert run.readiness.verdict is not Readiness.NOT_READY
    assert not any("критичных" in reason.lower() and "подтверждено" in reason.lower() for reason in run.readiness.reasons)
    assert any("подтвердил лишь частично" in reason and finding.id in reason for reason in run.readiness.reasons)
    assert not any("без семантической проверки" in reason and finding.id in reason for reason in run.readiness.reasons)
    # no confirmed evaluation prediction
    prediction = next(item for item in _run_eval().pipeline_prediction(run, "dev", "x")["predictions"]
                      if item["id"] == finding.id)
    assert prediction["confirmed"] is False and prediction["unconfirmed"] is True
    # every report format says the same
    markdown = render_markdown(run)
    assert PARTIAL_RU in markdown and "подтверждено частично" in markdown
    card = next(card for card in build_view(run).cards if card.id == finding.id) if hasattr(build_view(run), "cards") \
        else None
    if card is not None:
        assert any(PARTIAL_RU == value for _, value in card.fields)


# --------------------------------------------------------------------------- A. assurance


def test_A_assurance_ignores_no_unconfirmed_part(tmp_path):
    document = _document(tmp_path, 1)
    finding = _supported(_item(document, 1))
    assert finding.assurance is Assurance.CRITIC_SUPPORTED
    finding.unconfirmed_parts = ["для поля field_1"]
    assert finding.assurance is Assurance.UNVERIFIED  # was CRITIC_SUPPORTED: the flag did not reach the assurance
    finding.semantic = SemanticCheck(verdict=SemanticVerdict.SUPPORTED, method="rule")
    assert finding.assurance is Assurance.UNVERIFIED  # a rule-established item with an unsupported part is not proven
    finding.unconfirmed_parts = []
    assert finding.assurance is Assurance.ESTABLISHED_BY_RULE


# --------------------------------------------------------------------------- B. severity


def test_B_an_unconfirmed_part_never_justifies_critical_severity(tmp_path):
    document = _document(tmp_path, 1)
    finding = _supported(_item(document, 1), document=document)
    assert finding.severity is Severity.MAJOR  # stage 5П: a gap or an ambiguity is at most major — only a demonstrated conflict is critical
    finding.unconfirmed_parts = ["для поля field_1"]
    assign_severity(finding)
    assert finding.severity is Severity.MAJOR and PARTIAL_CAP in finding.severity_basis
    assert finding.impact_flags == Impact(**CRITICAL_FLAGS)  # no flag invented or dropped


# --------------------------------------------------------------------------- C. flag_unconfirmed


def test_C_the_consequence_of_an_unproven_part_is_removed_and_kept_in_the_notes(tmp_path):
    """Before (5З): the refuted part was flagged, but the consequence it alone justified stayed as «Чем грозит»."""
    document = _document(tmp_path, 2)
    finding = _item(document, 1, title=TITLE, explanation=EXPIRY)
    stated = f"{WRONG}: клиент не получит код и не подтвердит платёж."
    finding.impact = stated
    finding.owner_question = OwnerQuestion(question="Что происходит с платежом после истечения кода?",
                                           why_it_matters=stated)
    restatement = WireRestatement(title="Канал кода", explanation="Код приходит только на номер владельца карты.",
                                  removed=[WRONG])
    reason = narrow(finding, restatement, "критик", "Сужено.")
    assert reason
    assert flag_unconfirmed(finding, restatement, reason) == [WRONG]
    assert finding.impact is None and finding.owner_question.why_it_matters is None
    assert finding.owner_question.question == "Что происходит с платежом после истечения кода?"  # independent: kept
    assert f"последствие: «{stated}»" in finding.verification_notes[-1]  # the audit trail keeps the removed text
    card = "\n".join(_finding_card(None, finding))
    assert "Чем грозит" not in card  # not presented as the item's consequence...
    assert [line for line in card.splitlines() if stated in line] == [
        line for line in card.splitlines() if "Убраны поля, которые её повторяли" in line]  # ...only as removed text
    assert "Семантическая проверка:** подтверждено частично" in card


def test_C_an_independent_consequence_stays(tmp_path):
    document = _document(tmp_path, 2)
    finding = _item(document, 1, title=TITLE, explanation=EXPIRY)
    finding.impact = "Исход платежа после истечения кода нельзя проверить."
    restatement = WireRestatement(title="Канал кода", explanation="Код приходит только на номер владельца карты.",
                                  removed=[WRONG])
    reason = narrow(finding, restatement, "критик", "Сужено.")
    flag_unconfirmed(finding, restatement, reason)
    assert finding.impact == "Исход платежа после истечения кода нельзя проверить."


def test_C_a_disputed_part_the_critic_did_not_name_makes_the_whole_wording_unconfirmed(tmp_path):
    document = _document(tmp_path, 1)
    finding = _supported(_item(document, 1))
    flag_disputed(finding)
    assert finding.unconfirmed_parts == [DISPUTED] and finding.assurance is Assurance.UNVERIFIED
    assign_severity(finding)
    assert finding.severity is not Severity.CRITICAL
    card = "\n".join(_finding_card(None, finding))
    assert "дословно её не назвал" in card and f"«{DISPUTED}»" not in card


def test_C_the_critic_path_flags_a_refused_untraceable_restatement(tmp_path):
    """A restatement code refused, without a removed part it can trace: before, the item was published whole as
    CRITIC_SUPPORTED with only a note."""
    run = _review(tmp_path, _expiry, critic=lambda prompt: {TITLE: {
        "impact": CRITICAL_FLAGS,
        "restatement": {"title": "Канал кода", "explanation": "Код приходит только на номер владельца карты.",
                        "removed": ["совсем другой текст, которого нет"]}}})
    finding = _published(run, TITLE)
    assert finding.unconfirmed_parts == [DISPUTED] and finding.assurance is Assurance.UNVERIFIED
    assert finding.severity is not Severity.CRITICAL
    assert any("помечено как не подтверждённое" in note for note in finding.verification_notes)


# --------------------------------------------------------------------------- D. derivation


@pytest.mark.parametrize(("source", "restated", "why"), [
    # pieces of two clauses joined: the negation of one lands on the subject of the other
    ("Запрос с неверным токеном отклоняется, запрос с истёкшим токеном не отклоняется.",
     "Запрос с неверным токеном не отклоняется.", "stitch"),
    # the negation is kept, but it now governs the other recipient
    ("Счёт выставляется клиенту, партнёру не выставляется.", "Счёт клиенту партнёру не выставляется.", "stitch"),
    # a number of another clause moved onto this one
    ("Лимит 100, 200 для VIP.", "Лимит 100 для VIP.", "stitch"),
    # the condition marker is kept, but its number is gone: «после трёх попыток» is not «после попыток»
    ("Блокировка наступает после трёх неверных попыток.", "Блокировка наступает после неверных попыток.", "quantity"),
    ("Все запросы без токена отклоняются.", "Запросы без токена отклоняются.", "quantity"),
    ("Пользователь не может отменить бронь, если до начала меньше часа.",
     "Пользователь не может отменить бронь, если до начала часа.", "quantity"),
    ("Код действует 3 минуты.", "Код действует минуты.", "quantity"),
    # the condition marker is kept, but it now conditions the other code
    ("Сервер возвращает 409, если слот занят, и 423, если комната заблокирована.",
     "Сервер возвращает 409, если комната заблокирована.", "condition"),
    # the negation is kept, but it now belongs to another actor
    ("Клиент оплачивает заказ, курьер не доставляет и не возвращает деньги.",
     "Клиент оплачивает заказ и не возвращает деньги.", "negation"),
])
def test_D_a_deletion_that_changes_the_proposition_is_refused(source, restated, why):
    assert derivation(restated, source) == why


@pytest.mark.parametrize(("source", "restated"), [
    ("Не указан формат поля, и не указано, что происходит после отмены.", "Не указан формат поля."),  # whole clause
    ("Для операции не описаны коды ответа 400, 403 и 404 и тело ошибки.", "Для операции не описаны код ответа 400 и тело ошибки."),
    ("Коды 400, 403 и 404 не описаны, и тело ошибки не описано.", "Тело ошибки не описано."),
])
def test_D_a_whole_clause_or_a_trimmed_list_of_numbers_is_still_a_deletion(source, restated):
    assert derivation(restated, source) is None


def test_D_an_unnamed_word_level_deletion_is_refused_and_a_named_one_is_cut_by_code(tmp_path):
    """«Администратор может отменить бронь участника» → «Может отменить бронь» is a subsequence with no negation or
    condition lost, yet it drops the actor. Without the check naming it, the restatement is refused."""
    document = _document(tmp_path, 1)
    finding = _item(document, 1, title="Отмена брони не ограничена",
                    explanation="Администратор может отменить бронь участника без уведомления.")
    before = finding.explanation
    reason = narrow(finding, WireRestatement(explanation="Может отменить бронь без уведомления."), "критик", "Сужено.")
    assert reason and reason.startswith(UNNAMED) and finding.explanation == before and finding.original_wording is None
    # the same deletion, named: accepted
    named = narrow(finding, WireRestatement(explanation="Администратор может отменить бронь без уведомления.",
                                            removed=["участника"]), "критик", "Сужено.")
    assert named is None and finding.explanation == "Администратор может отменить бронь без уведомления."


def test_D_a_whole_sentence_may_go_without_being_named(tmp_path):
    document = _document(tmp_path, 1)
    finding = _item(document, 1, title="Формат поля не определён",
                    explanation="Не указан формат поля field_1. Значение 1001 хранится без единиц.")
    assert narrow(finding, WireRestatement(explanation="Не указан формат поля field_1."), "критик", "Сужено.") is None
    assert finding.explanation == "Не указан формат поля field_1."


# --------------------------------------------------------------------------- E. derived fields


@pytest.mark.parametrize(("restated", "previous"), [
    # the same words, a reversed relation
    ("Сервер отправляет код клиенту.", "Клиент отправляет код серверу."),
    # the same words, a moved condition
    ("Блокировка после оплаты не снимается.", "Блокировка не снимается после оплаты отмены."),
    # a new negation from the claim's vocabulary
    ("Клиент не получит возврат.", "Клиент получит возврат."),
    # a dropped condition
    ("Лимит не применяется.", "Лимит не применяется при оплате картой."),
])
def test_E_a_derived_field_is_only_a_deletion_of_its_own_previous_text(restated, previous):
    assert not _deletion_of(restated, previous)


def test_E_a_consequence_that_reverses_the_relation_in_the_claims_words_is_refused(tmp_path):
    """Before (5З): a derived field was accepted if every word was in the narrowed claim or in its old text."""
    document = _document(tmp_path, 1)
    finding = _item(document, 1, title="Отправка кода не описана",
                    explanation="Не описано, когда клиент отправляет код серверу и что сервер отвечает.")
    finding.impact = "Клиент отправляет код серверу повторно."
    finding.owner_question = OwnerQuestion(question="Когда клиент отправляет код серверу?", options=["Сразу", "После паузы"])
    refused = narrow(finding, WireRestatement(
        explanation="Не описано, когда клиент отправляет код серверу.", removed=["и что сервер отвечает"],
        consequence="Сервер отправляет код клиенту повторно.",
        owner_question=WireOwnerQuestion(question="Когда сервер отправляет код клиенту?", options=["Сразу"])),
        "критик", "Сужено.")
    assert refused is None and finding.explanation == "Не описано, когда клиент отправляет код серверу."
    assert finding.impact == "Клиент отправляет код серверу повторно."
    assert finding.owner_question.question == "Когда клиент отправляет код серверу?"


# --------------------------------------------------------------------------- F. code narrowing in the repeat check


def test_F_a_code_cut_in_the_repeat_check_recomputes_severity_without_new_flags(tmp_path):
    """Before (5З): after code's own cut the item kept the severity its flags gave the longer wording (critical)."""
    shared = "не указано, что происходит со значением после отмены операции"
    distinct = "Не указан формат хранения значения поля field_1"
    document = _document(tmp_path, 2)
    first = _supported(_item(document, 1, title="Формат поля field_1 и отмена не определены",
                             explanation=f"{distinct}. Также {shared}."), document=document)
    assert first.severity is Severity.MAJOR  # stage 5П: a gap is at most major; the stale cap is still printed below
    cover = _item(document, 2, block=1, title="Отмена операции не описана", explanation=f"В документе {shared}.")

    def decide(stage, ids, prompt):
        if stage.startswith("consolidate_restate"):  # a paraphrase: refused, so code cuts the named part itself
            return {"items": [{"item": first.candidate_id, "restatement": {
                "title": "Формат значения", "explanation": "Формат значения field_1 не определён.", "removed": [shared]}}]}
        return {"overlaps": [{"item": first.candidate_id, "covered_by": [cover.candidate_id], "whole": False,
                              "reasoning": "Отмена описана во втором замечании."}]}

    client, _ = _client(Script(decide))
    consolidate(client, document, [first, cover])
    assert first.explanation == f"{distinct}." and first.original_wording.narrowed_by[-1].endswith(PROGRAM_CUT.strip())
    assert first.impact_flags == Impact(**CRITICAL_FLAGS)  # the flags are not re-judged, none is invented
    assert first.severity is Severity.MAJOR and STALE_CAP in first.severity_basis


# --------------------------------------------------------------------------- reproducibility of request hashes

_PROMPTS = r"""
import hashlib, json, sys, tempfile
from pathlib import Path
from reqsentinel.llm.mock import MockProvider
from reqsentinel.pipeline.run import analyse
from tests.test_coverage_gaps import _complete, _doc, _settings
lines = [f"Лимит перевода по карте клиента для операции типа {index} задаётся в тенге." for index in range(1, 9)]
path, document = _doc(Path(tempfile.mkdtemp(dir=sys.argv[1])), "# Лимиты\n\n## Требования\n\n" + "\n\n".join(lines) + "\n", "limits.md")
base, seen = _complete(document), {}
def handler(stage, system, prompt):
    seen[stage] = hashlib.sha256((system + "\0" + prompt).encode()).hexdigest()
    seen[stage + ":terms"] = "общие термины: " in prompt
    return base(stage, system, prompt)
analyse(path, _settings(), MockProvider(handler))
print(json.dumps(seen, sort_keys=True))
"""


def test_every_request_is_the_same_in_every_process(tmp_path):
    """Before (5И): the shared-term hints of the set_logic prompt were ordered by idf only; equal weights kept the order
    of a Python set, which changes with PYTHONHASHSEED — so the same document gave a different request (and request
    hash) in every process, and resume or replay of a live run failed at set_logic."""
    import os
    import subprocess
    import sys

    root = Path(__file__).parents[1]
    outputs = []
    for seed in ("0", "1", "2", "3"):
        env = {**os.environ, "PYTHONHASHSEED": seed, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
        done = subprocess.run([sys.executable, "-c", _PROMPTS, str(tmp_path)], cwd=root, env=env, capture_output=True,
                              text=True, encoding="utf-8", check=True)
        outputs.append(done.stdout.strip().splitlines()[-1])
    assert '"set_logic:terms": true' in outputs[0]  # the fixture does exercise tied shared terms
    assert len(set(outputs)) == 1
