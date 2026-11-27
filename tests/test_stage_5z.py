"""Stage 5З regressions: narrowing only by deletion, hypotheses instead of invented claims, provider-neutral cut
answers, bounded comparison of linked pairs split across requests.

Every fixture here is generic (field names, codes, timers); none is taken from an evaluation or official document.
"""
from __future__ import annotations

import json

import httpx
import pytest

from reqsentinel import errors
from reqsentinel.config import Settings
from reqsentinel.errors import BudgetExceeded, LLMOutputError, LLMOutputTruncated
from reqsentinel.llm.base import Budget, StructuredClient, load_resume, provider_id_of, request_hash, usable_trace
from reqsentinel.llm.gemini import GeminiProvider
from reqsentinel.models import AnalysisRun, OwnerQuestion, PassStatus, SemanticVerdict
from reqsentinel.pipeline import consolidate as consolidation
from reqsentinel.pipeline.consolidate import BATCH_ITEMS, MAX_BATCHES, consolidate, plan_batches, truncated
from reqsentinel.pipeline.narrowing import NEW_CLAIM, NOTHING_LEFT, derivation, flag_unconfirmed, narrow
from reqsentinel.pipeline.run import hypotheses
from reqsentinel.pipeline.wire import WireRestatement
from reqsentinel.report.markdown import _finding_card, render_markdown

from .test_anthropic import Answer, build, stream
from .test_stage_5e import EXPIRY, WRONG, _expiry, _review
from .test_stage_5zh import Script, _client, _document, _ids, _item, _pass_reason
from .test_stage_e import _published

# --------------------------------------------------------------------------- 1. what counts as a deletion


@pytest.mark.parametrize(("source", "restated", "why"), [
    # a dropped negation turns «not described» into «described»
    ("Сервер не возвращает код 423 после блокировки.", "Сервер возвращает код 423 после блокировки.", "negation"),
    # a dropped condition, time or scope marker widens the claim
    ("Лимит не задан при оплате картой.", "Лимит не задан.", "condition"),
    ("Счётчик попыток сбрасывается после успешного входа.", "Счётчик попыток сбрасывается.", "condition"),
    ("Код действует в течение 3 минут.", "Код действует 3 минут.", "condition"),
    ("Только администратор может снять блокировку.", "Администратор может снять блокировку.", "condition"),
    ("Если код неверен, ответ сервера не описан.", "Ответ сервера не описан.", "condition"),
    # swapped actors are not a deletion (the order of the kept words is fixed)
    ("Клиент отправляет код серверу.", "Сервер отправляет код клиенту.", "new"),
    # a changed number is a new value
    ("Код действует 3 минуты.", "Код действует 5 минут.", "new"),
    # a new proposition
    ("Не описан ответ на код неверного формата.", "Не описано, расходует ли неверный формат попытку.", "new"),
])
def test_a_restatement_that_is_not_a_pure_deletion_is_named_for_what_it_changes(source, restated, why):
    assert derivation(restated, source) == why


@pytest.mark.parametrize(("source", "restated"), [
    # words deleted, inflection of the kept words may follow the deletion
    ("Для операции не описаны коды ответа 400, 403 и 404 и тело ошибки.", "Для операции не описаны код ответа 400 и тело ошибки."),
    # a whole conjunct (with its own inner «после») may be the removed part
    ("Не указан формат поля, и не указано, что происходит после отмены.", "Не указан формат поля."),
    ("Истечение кода и канал SMS не определены", "Истечение кода не определено"),
])
def test_a_pure_deletion_is_accepted(source, restated):
    assert derivation(restated, source) is None


def _two_part(tmp_path):
    document = _document(tmp_path, 2)
    finding = _item(document, 1, title="Формат поля field_1 и отмена не определены",
                    explanation="Не указан формат поля field_1. Не указано, что происходит со значением после отмены операции.")
    finding.impact = "Разработчики по-разному хранят значение поля field_1."
    return finding


def test_a_restatement_that_drops_a_negation_is_refused_and_code_cuts_the_named_part_itself(tmp_path):
    """Before (5Ж): any text sharing 60 % of its words with the wording passed. Now the model's text is refused (it lost
    the negation), and because the critic named the removed part verbatim, code cuts exactly that part."""
    finding = _two_part(tmp_path)
    flags_before = finding.impact_flags
    refused = narrow(finding, WireRestatement(
        title="Формат поля field_1 указан", explanation="Указан формат поля field_1.",
        removed=["Не указано, что происходит со значением после отмены операции"]), "критик", "Сужено.")
    assert refused is None
    assert finding.explanation == "Не указан формат поля field_1."
    assert finding.original_wording.narrowed_by == ["критик (сокращено программой)"]
    assert finding.impact_flags == flags_before
    note = finding.verification_notes[-1]
    assert "Переформулировку модели программа не приняла (переформулировка теряет отрицание" in note
    assert "отмен" not in finding.title.lower()  # the title stated the cut part: replaced by the kept sentence
    assert finding.title == "Не указан формат поля field_1"
    assert finding.proposed_claims == []  # a lost negation is no new claim


def test_a_restatement_that_adds_a_new_proposition_is_refused_and_kept_only_as_a_hypothesis(tmp_path):
    finding = _two_part(tmp_path)
    before = (finding.title, finding.explanation)
    refused = narrow(finding, WireRestatement(
        title="Повторная отправка не описана", explanation="Не описано, сколько раз сервер повторно отправляет уведомление."),
        "проверка повторов", "Сужено.")
    assert refused == NEW_CLAIM and (finding.title, finding.explanation) == before and finding.original_wording is None
    assert finding.proposed_claims == ["Не описано, сколько раз сервер повторно отправляет уведомление."]
    entries = hypotheses([finding])
    assert len(entries) == 1
    entry = entries[0]
    assert entry.hypothesis_of == finding.candidate_id and entry.candidate_id == ""
    assert entry.explanation == finding.proposed_claims[0] and entry.title.startswith("Гипотеза проверки: ")
    assert entry.owner_question is None and entry.suggestion is None and entry.impact is None
    assert entry.semantic.method == "hypothesis" and entry.semantic.verdict is SemanticVerdict.NOT_CHECKED
    assert [span.quote for span in entry.verified_spans] == [span.quote for span in finding.verified_spans] != []
    assert "не опубликована" in entry.verification_notes[0]


def test_a_restatement_that_removes_the_whole_wording_reports_that_nothing_is_left(tmp_path):
    document = _document(tmp_path, 1)
    finding = _item(document, 1, title="Ответ на неверный формат кода не описан",
                    explanation="Не описан ответ сервера на код неверного формата.")
    before = finding.model_dump()
    assert narrow(finding, WireRestatement(explanation="Не описано, расходует ли код неверного формата попытку.",
                                           removed=["Не описан ответ сервера на код неверного формата"]),
                  "проверка повторов", "Сужено.") == NOTHING_LEFT
    assert {**finding.model_dump(), "proposed_claims": []} == before  # unchanged, except the hypothesis it proposed


def test_a_paraphrased_title_is_refused_and_a_stale_title_gives_way_to_the_kept_sentence(tmp_path):
    document = _document(tmp_path, 3)
    finding = _item(document, 1, title="Поле field_1 и код 1003 не согласованы",
                    explanation="Поле field_1 не согласовано с кодом 1003 из операции 3.")
    assert narrow(finding, WireRestatement(title="Поле field_1 не описано", explanation="Поле field_1 не согласовано.",
                                           removed=["кодом 1003 из операции 3"]), "критик", "Сужено.") is None
    assert finding.title == "Поле field_1 не согласовано"  # «не описано» would change the claim; verbatim instead
    assert "1003" not in finding.title


def test_a_refuted_part_that_cannot_be_separated_is_flagged_and_never_presented_as_a_finding(tmp_path):
    """Before (5Ж): when narrowing failed the refuted part stayed in the card like any other part of the finding."""
    document = _document(tmp_path, 2)
    finding = _item(document, 1, title="Истечение кода и канал SMS не определены", explanation=EXPIRY)
    finding.suggestion = "Указать канал e-mail вместо SMS."
    finding.owner_question = OwnerQuestion(question="По какому каналу приходит код: e-mail или SMS?",
                                           options=["e-mail", "SMS"], why_it_matters="Последствие.")
    restatement = WireRestatement(title="Канал кода", explanation="Код приходит только на номер владельца карты.",
                                  removed=[WRONG])
    reason = narrow(finding, restatement, "критик", "Сужено.")
    assert reason == NEW_CLAIM and finding.explanation == EXPIRY  # cutting would leave «поэтому…» without its premise
    parts = flag_unconfirmed(finding, restatement, reason)
    assert parts == [WRONG] and finding.unconfirmed_parts == [WRONG]
    assert finding.owner_question is None and finding.suggestion is None  # both stated the refuted part
    assert "помечена как неподтверждённая" in finding.verification_notes[-1]
    card = "\n".join(_finding_card(None, finding))
    assert f"Не подтверждено, выводом отчёта не является:** «{WRONG}»" in card


def test_a_new_claim_of_the_critic_becomes_an_unpublished_hypothesis_of_the_run(tmp_path):
    run = _review(tmp_path, _expiry, critic=lambda prompt: {
        "Истечение кода и канал SMS не определены": {
            "reasoning": "Часть про e-mail опровергнута: PM-1 называет SMS.", "impact": {"blocks_testing": True},
            "restatement": {"title": "Блокировка карты не описана",
                            "explanation": "Не описано, блокируется ли карта после трёх неверных кодов.",
                            "removed": [WRONG]}}})
    finding = _published(run, "Истечение кода и канал SMS не определены")
    assert finding is not None and finding.unconfirmed_parts == [WRONG]
    entry = next(item for item in run.rejected_findings if item.hypothesis_of is not None)
    assert entry.explanation == "Не описано, блокируется ли карта после трёх неверных кодов."
    assert entry.hypothesis_of == finding.candidate_id and entry.id.startswith("X-")
    assert finding.id in entry.verification_notes[0]  # the request-local id became the report id
    assert run.summary.hypotheses_total == 1
    assert run.summary.candidates_total == len(run.findings) + run.summary.candidates_rejected + run.summary.candidates_merged
    markdown = render_markdown(run)
    assert "гипотезы проверок: 1" in markdown and "Гипотеза проверки: Не описано, блокируется ли карта" in markdown
    assert all("блокируется ли карта" not in item.explanation for item in run.findings)
    restored = AnalysisRun.model_validate_json(run.model_dump_json())
    assert restored.summary.hypotheses_total == 1


# --------------------------------------------------------------------------- 2. repeats: whole, partial, distinct values


def _overlap(tmp_path, restated, cover_question=False):
    """An F-007-shaped case: the item's own wording is wholly inside its cover; the model's «distinct part» comes from
    its own reasoning (whether a wrong format spends an attempt), which the item never said."""
    document = _document(tmp_path, 2)
    item = _item(document, 1, title="Ответ на неверный формат кода не описан",
                 explanation="Не описан ответ сервера на код неверного формата.")
    cover = _item(document, 2, block=1, title="Ответы на ошибки проверки не описаны",
                  explanation="Не описаны ответы сервера на неверный токен, код неверного формата и истёкший срок.")
    if cover_question:
        cover.category = consolidation.Category.QUESTION

    def decide(stage, ids, prompt):
        if stage.startswith("consolidate_restate"):
            return {"items": [{"item": item.candidate_id, "restatement": restated}]}
        return {"overlaps": [{"item": item.candidate_id, "covered_by": [cover.candidate_id], "whole": False,
                              "reasoning": "Ответ на неверный формат описан во втором замечании."}]}

    client, provider = _client(Script(decide))
    return consolidate(client, document, [item, cover]), item, cover


def test_a_partial_repeat_whose_distinct_part_is_the_models_own_inference_is_merged_as_a_whole_repeat(tmp_path):
    """Before (5Ж): the restatement «Не описано, расходует ли неверный формат попытку» shared enough words with the
    critic's reasoning and was published as the item's distinct part — a claim the document never supported."""
    outcome, item, cover = _overlap(tmp_path, {
        "title": "Расход попытки не описан", "explanation": "Не описано, расходует ли код неверного формата попытку из лимита.",
        "removed": ["Не описан ответ сервера на код неверного формата"]})
    assert item.duplicate and item in outcome.merged and not cover.duplicate
    assert item.proposed_claims == ["Не описано, расходует ли код неверного формата попытку из лимита."]
    assert any("собственного утверждения не осталось" in note for note in item.verification_notes)
    assert "оказавшиеся полными после проверки переформулировки: 1" in _pass_reason(outcome.record)
    assert outcome.record.status is PassStatus.DONE


def test_a_partial_repeat_the_model_marks_as_nothing_distinct_is_merged(tmp_path):
    outcome, item, cover = _overlap(tmp_path, {"title": "Ответ на неверный формат", "explanation": "Ничего нового.",
                                               "nothing_distinct": True})
    assert item.duplicate and not cover.duplicate
    assert any("модель указала, что собственной части нет" in note for note in item.verification_notes)


def test_nothing_distinct_never_folds_a_defect_into_a_question(tmp_path):
    outcome, item, cover = _overlap(tmp_path, {"title": "—", "explanation": "Ничего нового.", "nothing_distinct": True},
                                    cover_question=True)
    assert not item.duplicate and item.original_wording is None
    assert "объединение не позволено правилами" in _pass_reason(outcome.record)


def test_a_group_member_naming_its_own_values_is_restated_not_merged(tmp_path):
    """A «same problem» decision that would drop a value only the merged item names (another field) is turned into a
    partial repeat: the item keeps its own part."""
    document = _document(tmp_path, 2)
    keeper = _item(document, 1, block=1)
    other = _item(document, 2, block=1, explanation="Для поля field_2 не указан формат хранения значения, как и для поля field_1.")

    def decide(stage, ids, prompt):
        if stage.startswith("consolidate_restate"):
            return {"items": [{"item": other.candidate_id, "restatement": {
                "title": "Не задан формат поля field_2", "explanation": "Для поля field_2 не указан формат хранения значения.",
                "removed": ["как и для поля field_1"]}}]}
        return {"groups": [{"keep": keeper.candidate_id, "same": [other.candidate_id], "reasoning": "Одинаковые."}]}

    client, provider = _client(Script(decide))
    outcome = consolidate(client, document, [keeper, other])
    assert not other.duplicate and not outcome.merged
    assert other.explanation == "Для поля field_2 не указан формат хранения значения."
    assert "Не объединено целиком по решению программы: 1" in _pass_reason(outcome.record)
    assert [stage for stage, _, _ in provider.calls] == ["consolidate", "consolidate_restate"]


# --------------------------------------------------------------------------- 3. bounds of the repeat check


@pytest.mark.parametrize(("count", "requests", "status"), [
    (BATCH_ITEMS, 1, PassStatus.DONE), (BATCH_ITEMS + 1, 2, PassStatus.DONE),
    (MAX_BATCHES * BATCH_ITEMS, MAX_BATCHES, PassStatus.DONE), (MAX_BATCHES * BATCH_ITEMS + 1, MAX_BATCHES, PassStatus.FAILED),
])
def test_batch_boundaries_of_unlinked_items(tmp_path, count, requests, status):
    document = _document(tmp_path, count)
    items = [_item(document, number) for number in range(1, count + 1)]
    client, provider = _client(Script())
    outcome = consolidate(client, document, items)
    assert len(provider.calls) == requests and outcome.record.status is status
    assert outcome.record.units_checked == min(count, MAX_BATCHES * BATCH_ITEMS)
    assert outcome.record.units_excluded == max(0, count - MAX_BATCHES * BATCH_ITEMS)
    if status is PassStatus.FAILED:
        assert "сверх предела" in outcome.record.reason and len(outcome.record.unconfirmed) == 1


OVER = BATCH_ITEMS + 8  # a linked group that does not fit one request (40 while a request held 32; stage 5К: 48)


def test_a_linked_group_larger_than_one_request_has_every_pair_compared(tmp_path):
    """Eight items more than one request holds, all citing one place: the pairs across the cut (8 × BATCH_ITEMS) are
    compared in two bridge requests, so the pass is complete — and says how the pairs were covered."""
    document = _document(tmp_path, OVER)
    items = [_item(document, number, block=1) for number in range(1, OVER + 1)]
    client, provider = _client(Script())
    outcome = consolidate(client, document, items)
    stages = [stage for stage, _, _ in provider.calls]
    assert stages == ["consolidate_01", "consolidate_02", "consolidate_bridge_01", "consolidate_bridge_02"]
    assert all(len(_ids(prompt)) <= BATCH_ITEMS for _, _, prompt in provider.calls)
    assert outcome.record.status is PassStatus.DONE
    every = OVER * (OVER - 1) // 2
    assert any(note.startswith("Пары замечаний") and f"{every}; сравнены в одном запросе — {every}; не сравнены — 0" in note
               for note in outcome.record.notes)


def test_a_duplicate_across_the_cut_is_found_by_a_bridge_request(tmp_path):
    document = _document(tmp_path, OVER)
    items = [_item(document, number, block=1, title="Формат поля не задан", explanation="Формат значения поля не задан.")
             for number in range(1, OVER + 1)]
    last = f"C{OVER:03d}"  # the first and the last item are in different requests
    script = Script(lambda stage, ids, prompt: {"groups": [{"keep": "C001", "same": [last], "reasoning": "Одно и то же."}]}
                    if stage == "consolidate_bridge_01" else {})
    client, _ = _client(script)
    outcome = consolidate(client, document, items)
    assert [item.candidate_id for item in outcome.merged] == [last]
    assert outcome.record.status is PassStatus.DONE


def test_a_budget_stop_in_a_bridge_request_stops_the_pass_without_losing_items(tmp_path):
    document = _document(tmp_path, OVER)
    items = [_item(document, number, block=1) for number in range(1, OVER + 1)]
    script = Script(lambda stage, ids, prompt: BudgetExceeded("лимит", "") if "bridge" in stage else {})
    client, provider = _client(script)
    outcome = consolidate(client, document, items)
    assert isinstance(outcome.error, BudgetExceeded) and outcome.record.status is PassStatus.FAILED
    assert len(provider.calls) == 3 and not any(item.duplicate for item in items)
    assert "Не сравнивались между собой" in outcome.record.reason


def test_plan_batches_never_exceeds_its_bounds_for_a_huge_linked_group(tmp_path):
    huge = MAX_BATCHES * BATCH_ITEMS + 58  # 250 while a request held 32 items
    document = _document(tmp_path, huge)
    items = [_item(document, number, block=1) for number in range(1, huge + 1)]
    pairs = consolidation.link_pairs(items, {})
    batches, left = plan_batches(items, pairs)
    assert len(batches) == MAX_BATCHES and all(len(batch) <= BATCH_ITEMS for batch in batches)
    assert len(left) == huge - MAX_BATCHES * BATCH_ITEMS
    bridges = consolidation.plan_bridges(batches, pairs, {item.candidate_id: item for item in items})
    assert len(bridges) <= consolidation.MAX_BRIDGES and all(len(bridge) <= BATCH_ITEMS for bridge in bridges)


# --------------------------------------------------------------------------- 4. cut answers, whichever provider


def _gemini(responses):
    queue = list(responses)
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return queue.pop(0)

    settings = Settings(api_key="test-key-not-real", min_interval_s=0, max_retries=2, review_batch_size=4, fallback_models=[])
    return GeminiProvider(settings, transport=httpx.MockTransport(handler), sleep=lambda _: None), sent


def _gemini_answer(text: str, finish: str = "STOP", prompt_tokens: int = 1200, output: int = 300, thoughts: int = 50):
    return httpx.Response(200, json={
        "candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": finish}],
        "usageMetadata": {"promptTokenCount": prompt_tokens, "candidatesTokenCount": output, "thoughtsTokenCount": thoughts},
        "modelVersion": "gemini-test"})


EMPTY = '{"groups": [], "overlaps": [], "scope_links": []}'


def test_a_gemini_answer_cut_at_max_tokens_is_a_typed_cut_with_safe_diagnostics(tmp_path):
    """Before (5Ж): Gemini's MAX_TOKENS was a bare output error without diagnostics, so the repeat check — which looked
    for Anthropic's `stop_reason` — never retried or split it."""
    provider, sent = _gemini([_gemini_answer('{"groups": [{"keep": "C0', finish="MAX_TOKENS")])
    traces = tmp_path / "traces" / "run-1"
    client = StructuredClient(provider=provider, budget=Budget(20, 0), min_interval_s=0, trace_dir=traces)
    with pytest.raises(LLMOutputTruncated) as caught:
        client.call("consolidate", "system", "prompt", consolidation.WireConsolidation, max_output_tokens=5000)
    error = caught.value
    assert isinstance(error, LLMOutputError) and error.code == errors.LLMOutputError("", "").code and truncated(error)
    assert sent[0]["generationConfig"]["maxOutputTokens"] == 5000
    diagnostics = error.diagnostics
    assert diagnostics["stop_reason"] == "max_tokens" and diagnostics["provider_reason"] == "MAX_TOKENS"
    assert diagnostics["max_tokens"] == 5000 and diagnostics["input_tokens"] == 1200
    assert diagnostics["output_tokens"] == 350 and diagnostics["thinking_tokens"] == 50
    assert diagnostics["answer"]["lists"]["groups"]["cut_element"] is True
    record = client.records[0]
    assert record.failed and record.prompt_tokens == 1200 and record.output_tokens == 350 and record.max_output_tokens == 5000
    failed = json.loads(next(traces.glob("*.failed.json")).read_text(encoding="utf-8"))
    assert failed["diagnostics"]["provider_reason"] == "MAX_TOKENS" and failed["max_output_tokens"] == 5000
    assert '"keep"' not in json.dumps(failed)  # the shape of the cut answer, never its text


def test_an_anthropic_answer_cut_at_max_tokens_is_the_same_typed_cut(tmp_path):
    provider, _, _ = build(tmp_path, lambda n, r: stream('{"verdict": "fi', stop="max_tokens", output_tokens=6000))
    client = StructuredClient(provider=provider, budget=Budget(20, 0), min_interval_s=0)
    with pytest.raises(LLMOutputTruncated) as caught:
        client.call("stage_x", "system", "prompt", Answer, max_output_tokens=6000)
    assert truncated(caught.value) and caught.value.diagnostics["provider_reason"] == "max_tokens"
    assert caught.value.diagnostics["max_tokens"] == 6000


def test_the_repeat_check_retries_and_splits_a_cut_gemini_answer(tmp_path):
    document = _document(tmp_path, 6)
    items = [_item(document, number, title=f"Тема {word}", explanation=f"Описание {word} не задано полностью.")
             for number, word in zip(range(1, 7), ("альфа", "бета", "гамма", "дельта", "эпсилон", "дзета"), strict=True)]
    cut = _gemini_answer('{"groups": [', finish="MAX_TOKENS")
    provider, sent = _gemini([cut, _gemini_answer('{"groups": [', finish="MAX_TOKENS"), _gemini_answer(EMPTY),
                              _gemini_answer(EMPTY)])
    client = StructuredClient(provider=provider, budget=Budget(20, 0), min_interval_s=0)
    outcome = consolidate(client, document, items)
    assert [record.stage for record in client.records] == ["consolidate", "consolidate_retry", "consolidatea", "consolidateb"]
    assert outcome.record.status is PassStatus.DONE and "разделён на две части" in _pass_reason(outcome.record)
    limits = [body["generationConfig"]["maxOutputTokens"] for body in sent]
    assert limits[0] == limits[1] == consolidation.decision_tokens(6, 0) and limits[2] == consolidation.decision_tokens(3, 0)


def test_a_gemini_stage_limit_reaches_the_request_the_token_reserve_the_hash_the_trace_and_resume(tmp_path):
    answer = _gemini_answer('{"verdict": "fine", "score": 0.5}')
    provider, sent = _gemini([answer, answer])
    traces = tmp_path / "traces" / "run-1"
    tight = Budget(20, 7000)  # holds a 6 000-token stage limit, not the global 32 000
    client = StructuredClient(provider=provider, budget=tight, min_interval_s=0, trace_dir=traces)
    client.call("stage_x", "system text", "prompt text", Answer, max_output_tokens=6000)
    assert sent[0]["generationConfig"]["maxOutputTokens"] == 6000 and client.records[0].max_output_tokens == 6000
    with pytest.raises(BudgetExceeded):
        StructuredClient(provider=provider, budget=Budget(20, 7000), min_interval_s=0).call(
            "stage_y", "system text", "other prompt", Answer)
    trace = json.loads(next(traces.glob("*.json")).read_text(encoding="utf-8"))
    current = provider_id_of(provider)
    assert trace["max_output_tokens"] == 6000 and usable_trace(trace)
    assert trace["request_sha256"] == request_hash(provider.model, "system text", "prompt text", current, 6000)
    resumed = StructuredClient(provider=provider, budget=Budget(20, 0), min_interval_s=0,
                               resume=load_resume(tmp_path / "traces"))
    resumed.call("stage_x", "system text", "prompt text", Answer, max_output_tokens=6000)
    assert resumed.resumed_calls == 1 and len(sent) == 1
    resumed.call("stage_x", "system text", "prompt text", Answer, max_output_tokens=7000)
    assert resumed.resumed_calls == 1 and len(sent) == 2
