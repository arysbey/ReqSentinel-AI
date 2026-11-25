"""Deterministic rules: each rule has positive controls (it must fire) and negative controls (it must stay silent).

The documents below are synthetic and deliberately unrelated to the organisers' materials: other domains, other
identifiers, other values. Rules must work on the mechanism (arithmetic, identifiers, RFC 9110 semantics, units,
ranges, structure, state machines), never on remembered wording.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from reqsentinel.analysis.facts import collect, transitions
from reqsentinel.analysis.rules import run_rules
from reqsentinel.ingest import load_document
from reqsentinel.models import Block, BlockKind, Category

from .conftest import FIXTURES


def _doc(tmp_path, text: str, name: str = "spec.md"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return load_document(path)


def _rules(tmp_path, text: str):
    document = _doc(tmp_path, text)
    candidates, relations = run_rules(document, collect(document))
    return document, candidates, relations


def _ids(candidates) -> list[str]:
    return [candidate.rule_id for candidate in candidates]


def _evidence_is_verbatim(document, candidate) -> bool:
    return all(quote and quote in document.block(block_id).text for block_id, quote in candidate.evidence)


# --------------------------------------------------------------------------- arithmetic of worked examples

FEE = "# Переводы\n\n## Комиссия\n\n* **TR-1.** Комиссия за перевод составляет 2 % от суммы перевода.\n\n## Пример\n\n"


def test_percent_example_that_disagrees_with_the_rate_is_a_candidate(tmp_path):
    document, candidates, relations = _rules(tmp_path, FEE + "Перевод на 5 000 ₽ — комиссия за перевод 150 ₽.\n")
    assert _ids(candidates) == ["arith.percent_example"]
    assert not candidates[0].mechanical  # a heuristic: the critic still has to confirm it
    assert relations and relations[0].consistent is False
    assert _evidence_is_verbatim(document, candidates[0])


@pytest.mark.parametrize("example", [
    "Перевод на 5 000 ₽ — комиссия за перевод 100 ₽.",       # exact
    "Перевод на 333 ₽ — комиссия за перевод 7 ₽.",           # 6,66 rounded up
    "Перевод на 1 234,50 ₽ — комиссия за перевод 24,69 ₽.",  # decimal comma
])
def test_percent_example_that_agrees_is_a_checked_relation_not_a_finding(tmp_path, example):
    _, candidates, relations = _rules(tmp_path, FEE + example + "\n")
    assert candidates == []
    assert len(relations) == 1 and relations[0].consistent and Decimal(2) in relations[0].values


def test_percent_example_with_a_cap_or_several_rates_is_left_to_the_reviewers(tmp_path):
    capped = FEE.replace("суммы перевода.", "суммы перевода, но не более 120 ₽.")
    _, candidates, _ = _rules(tmp_path, capped + "Перевод на 10 000 ₽ — комиссия за перевод 120 ₽.\n")
    assert candidates == []
    several = FEE + "* **TR-2.** Для премиальных клиентов комиссия за перевод — 1,5 %.\n\nПеревод на 5 000 ₽ — комиссия за перевод 60 ₽.\n"
    _, candidates, _ = _rules(tmp_path, several)
    assert candidates == []  # which rate the example illustrates is unclear: no accusation


# --------------------------------------------------------------------------- identifiers and references

IDS = "# Бронирование\n\n* **BK-1.** Клиент выбирает дату визита.\n* **BK-2.** Клиент выбирает специалиста.\n"


def test_identifier_defined_twice_is_a_mechanical_finding(tmp_path):
    document, candidates, _ = _rules(tmp_path, IDS + "* **BK-2.** Клиент получает напоминание за сутки.\n")
    found = [candidate for candidate in candidates if candidate.rule_id == "id.duplicate_definition"]
    assert len(found) == 1 and found[0].mechanical and "BK-2" in found[0].title
    assert _evidence_is_verbatim(document, found[0]) and len(found[0].evidence) == 2


def test_unique_identifiers_and_verbatim_repeats_are_not_duplicates(tmp_path):
    _, candidates, _ = _rules(tmp_path, IDS)
    assert "id.duplicate_definition" not in _ids(candidates)
    repeat = IDS + "* **BK-2.** Клиент выбирает специалиста.\n"  # BK-2 appears twice with the SAME text
    document, candidates, _ = _rules(tmp_path, repeat)
    repeats = [block.text for block in document.blocks if "BK-2" in block.text]
    assert len(repeats) == 2 and repeats[0] == repeats[1]  # the control really contains a verbatim repeat
    assert "id.duplicate_definition" not in _ids(candidates)


MATRIX = "\n## Трассировка\n\n| Требование | Тест |\n| --- | --- |\n| BK-1 | TC-1 |\n| BK-2 | TC-2 |\n"


def test_traceability_matrix_rows_do_not_redefine_ids_defined_in_the_body(tmp_path):
    _, candidates, _ = _rules(tmp_path, IDS + MATRIX)
    assert "id.duplicate_definition" not in _ids(candidates)  # rows REFER to BK-1/BK-2 defined in the list above


def test_two_rows_of_one_table_with_the_same_id_are_a_duplicate_definition(tmp_path):
    table = "# Тесты\n\n| Тест | Шаг |\n| --- | --- |\n| TC-1 | Открыть форму |\n| TC-1 | Отправить форму |\n| TC-2 | Выйти |\n"
    document, candidates, _ = _rules(tmp_path, table)
    found = [candidate for candidate in candidates if candidate.rule_id == "id.duplicate_definition"]
    assert len(found) == 1 and "TC-1" in found[0].title and _evidence_is_verbatim(document, found[0])
    separate = table.replace("| TC-1 | Отправить форму |\n", "") + "\n## Другая таблица\n\n| Тест | Шаг |\n| --- | --- |\n| TC-1 | Повтор |\n"
    _, candidates, _ = _rules(tmp_path, separate)
    assert "id.duplicate_definition" not in _ids(candidates)  # one row per table: no table defines the id twice


def test_reference_to_a_missing_item_of_the_documents_own_scheme(tmp_path):
    document, candidates, _ = _rules(tmp_path, IDS + "\nПравила отмены описаны в BK-7.\n")
    found = [candidate for candidate in candidates if candidate.rule_id == "id.unresolved_reference"]
    assert len(found) == 1 and "BK-7" in found[0].title and _evidence_is_verbatim(document, found[0])


def test_unresolved_reference_goes_through_the_critic_not_the_mechanical_path(tmp_path):
    _, candidates, _ = _rules(tmp_path, IDS + "\nПравила отмены описаны в BK-7.\n")
    (found,) = [candidate for candidate in candidates if candidate.rule_id == "id.unresolved_reference"]
    assert not found.mechanical


def test_id_that_is_the_whole_content_of_a_table_cell_in_any_column_is_defined(tmp_path):
    table = "\n## Каталог\n\n| Раздел | Код |\n| --- | --- |\n| Отмена | BK-7 |\n"
    _, candidates, _ = _rules(tmp_path, IDS + "\nПравила отмены описаны в BK-7.\n" + table)
    assert "id.unresolved_reference" not in _ids(candidates)  # non-first-column id
    _, candidates, _ = _rules(tmp_path, IDS + "\nПравила отмены описаны в BK-8.\n" + table)
    assert [c.title for c in candidates if c.rule_id == "id.unresolved_reference"] == ["Ссылка на несуществующий пункт BK-8"]


def test_references_to_existing_items_or_foreign_schemes_are_fine(tmp_path):
    _, candidates, _ = _rules(tmp_path, IDS + "\nСм. BK-2. Хранение данных — по ISO-27001 и ГОСТ-34.\n")
    assert "id.unresolved_reference" not in _ids(candidates)


# --------------------------------------------------------------------------- HTTP semantics

API = "# API бронирования\n\n## Ответы\n\n"


def test_status_code_with_another_codes_reason_phrase(tmp_path):
    document, candidates, _ = _rules(tmp_path, API + "* 202 Created — бронь сохранена.\n* 409 Conflict — слот занят.\n")
    found = [candidate for candidate in candidates if candidate.rule_id == "http.status_reason_mismatch"]
    assert len(found) == 1 and "202" in found[0].title and "201" in found[0].title
    assert found[0].mechanical and found[0].reference.startswith("RFC 9110") and _evidence_is_verbatim(document, found[0])


def test_matching_reason_phrases_and_years_are_not_status_codes(tmp_path):
    # "429 запросов" is a code of the reason table that is NOT adjacent to a reason phrase (the old «300 Conflict-free»
    # case was vacuous: 300 is not in the table at all)
    _, candidates, _ = _rules(tmp_path, API + "* 201 Created — бронь сохранена.\n* 404 Not Found — брони нет.\n"
                                              "* Версия от 2026 года; лимит 429 запросов в минуту, режим Conflict.\n")
    assert "http.status_reason_mismatch" not in _ids(candidates)


@pytest.mark.parametrize("sentence", [
    "Сервис возвращает 200 только когда счёт найден, а заявка created позже.",
    "Лимит 500 тенге, заявка accepted.",
    "Метод returns 200 when the account is found.",
    "Ошибка 409 возникает, если слот занят; ответ created не используется.",
])
def test_reason_phrase_that_is_merely_nearby_is_not_attached_to_the_code(tmp_path, sentence):
    _, candidates, _ = _rules(tmp_path, API + f"* {sentence}\n")
    assert "http.status_reason_mismatch" not in _ids(candidates)


@pytest.mark.parametrize("line", ["* 202 - Created", "* 202: Created", "* 202 – Created", "* 202 Created"])
def test_reason_phrase_attached_by_a_dash_colon_or_space_is_checked(tmp_path, line):
    document, candidates, _ = _rules(tmp_path, API + line + "\n")
    (found,) = [candidate for candidate in candidates if candidate.rule_id == "http.status_reason_mismatch"]
    assert _evidence_is_verbatim(document, found)


def test_code_and_reason_phrase_in_adjacent_table_cells_are_checked(tmp_path):
    table = "| Код | Описание | Пояснение |\n| --- | --- | --- |\n| 202 | Created | Бронь сохранена |\n| 404 | Not Found | Брони нет |\n"
    document, candidates, _ = _rules(tmp_path, API + table)
    (found,) = [candidate for candidate in candidates if candidate.rule_id == "http.status_reason_mismatch"]
    assert "202" in found.title and _evidence_is_verbatim(document, found)
    far = "| Код | Описание | Пояснение |\n| --- | --- | --- |\n| 202 | Бронь сохранена | Created позже |\n"
    _, candidates, _ = _rules(tmp_path, API + far)
    assert "http.status_reason_mismatch" not in _ids(candidates)  # the phrase is not in a cell adjacent to the code


def test_safe_method_named_as_a_change_operation(tmp_path):
    document, candidates, _ = _rules(tmp_path, "# API профиля\n\n## Изменение профиля\n\n`GET /profile/update` — "
                                               "изменяет адрес доставки клиента.\n")
    found = [candidate for candidate in candidates if candidate.rule_id == "http.safe_method_changes_state"]
    assert len(found) == 1 and not found[0].mechanical and _evidence_is_verbatim(document, found[0])


@pytest.mark.parametrize("text", [
    "## Получение брони\n\n`GET /bookings/{id}` — возвращает бронь.\n\n| Поле | Тип |\n| --- | --- |\n| createdAt | дата создания |\n",
    "## Изменение брони\n\n`POST /bookings/update` — сохраняет новую дату.\n",
    "## Удаление брони\n\n`DELETE /bookings/{id}` — удаляет бронь.\n",
])
def test_reads_and_unsafe_methods_are_not_flagged(tmp_path, text):
    _, candidates, _ = _rules(tmp_path, "# API\n\n" + text)
    assert "http.safe_method_changes_state" not in _ids(candidates)


def test_same_field_with_different_types_in_two_tables(tmp_path):
    tables = ("# API\n\n## Запрос\n\n| Параметр | Тип | Описание |\n| --- | --- | --- |\n| amount | integer | Сумма |\n"
              "| currency | string | Валюта |\n\n## Ответ\n\n| Параметр | Тип | Описание |\n| --- | --- | --- |\n"
              "| amount | string | Сумма |\n| currency | string | Валюта |\n")
    document, candidates, _ = _rules(tmp_path, tables)
    found = [candidate for candidate in candidates if candidate.rule_id == "api.field_type_mismatch"]
    assert len(found) == 1 and "amount" in found[0].title and _evidence_is_verbatim(document, found[0])
    _, candidates, _ = _rules(tmp_path, tables.replace("| amount | string |", "| amount | integer |"))
    assert "api.field_type_mismatch" not in _ids(candidates)


# --------------------------------------------------------------------------- money units and ranges

UNITS = "# Счета\n\n* **AC-1.** Баланс хранится в копейках.\n* **AC-2.** Минимальный платёж — 500 рублей.\n"


def test_amounts_in_major_and_minor_units_without_conversion_rule_is_a_question(tmp_path):
    document, candidates, _ = _rules(tmp_path, UNITS)
    found = [candidate for candidate in candidates if candidate.rule_id == "money.mixed_units"]
    assert len(found) == 1 and found[0].category is Category.QUESTION and _evidence_is_verbatim(document, found[0])


def test_stated_conversion_rule_or_single_unit_is_fine(tmp_path):
    _, candidates, _ = _rules(tmp_path, UNITS + "* **AC-3.** 1 рубль = 100 копеек, округление вниз.\n")
    assert "money.mixed_units" not in _ids(candidates)
    _, candidates, _ = _rules(tmp_path, UNITS.replace("в копейках", "в рублях"))
    assert "money.mixed_units" not in _ids(candidates)


def test_ranges_sharing_one_bound_but_not_the_other(tmp_path):
    text = "# Кредит\n\n* **CR-1.** Возраст заёмщика — от 21 до 65 лет.\n\n## Проверки\n\nСкоринг допускает возраст от 21 до 70 лет.\n"
    document, candidates, _ = _rules(tmp_path, text)
    found = [candidate for candidate in candidates if candidate.rule_id == "num.range_mismatch"]
    assert len(found) == 1 and _evidence_is_verbatim(document, found[0])


@pytest.mark.parametrize("second", ["Скоринг допускает возраст от 21 до 65 лет.", "Срок кредита — от 3 до 36 месяцев."])
def test_identical_or_unrelated_ranges_are_fine(tmp_path, second):
    text = f"# Кредит\n\n* **CR-1.** Возраст заёмщика — от 21 до 65 лет.\n\n## Проверки\n\n{second}\n"
    _, candidates, _ = _rules(tmp_path, text)
    assert "num.range_mismatch" not in _ids(candidates)


# --------------------------------------------------------------------------- structure and state machines


def test_empty_or_placeholder_section_is_a_candidate_for_the_critic(tmp_path):
    """Changed on purpose: a PDF figure has no text, so an «empty» section is not proven by code; the critic decides."""
    document, candidates, _ = _rules(tmp_path, "# Сервис\n\n## Обработка ошибок\n\nTBD\n\n## Журналирование\n\n"
                                               "Все запросы записываются в журнал.\n")
    found = [candidate for candidate in candidates if candidate.rule_id == "doc.empty_section"]
    assert len(found) == 1 and "Обработка ошибок" in found[0].title and not found[0].mechanical
    assert _evidence_is_verbatim(document, found[0])


def test_document_title_followed_directly_by_a_heading_is_not_an_empty_section(tmp_path):
    _, candidates, _ = _rules(tmp_path, "# Спецификация сервиса\n\n# Введение\n\nСервис принимает заявки.\n")
    assert "doc.empty_section" not in _ids(candidates)
    _, candidates, _ = _rules(tmp_path, "# Спецификация сервиса\n\nСервис принимает заявки.\n\n# Обработка ошибок\n\nTBD\n")
    assert [c.title for c in candidates if c.rule_id == "doc.empty_section"] == ["Раздел «Обработка ошибок» не заполнен"]


def test_filled_sections_parents_and_unsigned_approvals_are_not_empty(tmp_path):
    text = ("# Сервис\n\n## Требования\n\n### Доступ\n\nВход по одноразовому коду.\n\n## Согласование\n\n"
            "| Роль | ФИО | Подпись |\n| --- | --- | --- |\n| | | |\n")
    _, candidates, _ = _rules(tmp_path, text)
    assert "doc.empty_section" not in _ids(candidates)


def test_transition_out_of_a_final_state_is_a_candidate(tmp_path):
    text = ("# Заказы\n\n* **OR-1.** CLOSED — конечный статус заказа.\n"
            "* **OR-2.** Оператор может перевести заказ из статуса CLOSED в ACTIVE по запросу клиента.\n")
    document, candidates, _ = _rules(tmp_path, text)
    found = [candidate for candidate in candidates if candidate.rule_id == "state.transition_conflict"]
    assert len(found) == 1 and "CLOSED → ACTIVE" in found[0].title and _evidence_is_verbatim(document, found[0])


def test_transition_allowed_in_one_place_and_forbidden_in_another(tmp_path):
    text = ("# Заявки\n\n* **RQ-1.** Заявка переходит из «Черновик» в «Отправлена» после подписи.\n"
            "* **RQ-2.** Заявка не может перейти из «Черновик» в «Отправлена» без проверки адреса.\n")
    _, candidates, _ = _rules(tmp_path, text)
    assert "state.transition_conflict" in _ids(candidates)


def test_ordinary_words_and_consistent_lifecycles_are_not_state_conflicts(tmp_path):
    text = ("# Заказы\n\n* **OR-1.** Данные переносятся из списка в таблицу отчёта.\n"
            "* **OR-2.** Заказ переходит из NEW в PAID после оплаты; PAID → SHIPPED после отгрузки.\n"
            "* **OR-3.** SHIPPED — конечный статус.\n")
    _, candidates, _ = _rules(tmp_path, text)
    assert "state.transition_conflict" not in _ids(candidates)
    assert transitions(Block(id="B1", kind=BlockKind.PARAGRAPH, text="Данные переносятся из списка в таблицу.")) == []


# --------------------------------------------------------------------------- every rule's evidence survives anchoring

POSITIVE = {
    "arith.percent_example": FEE + "Перевод на 5 000 ₽ — комиссия за перевод 150 ₽.\n",
    "id.duplicate_definition": IDS + "* **BK-2.** Клиент получает напоминание за сутки.\n",
    "id.unresolved_reference": IDS + "\nПравила отмены описаны в BK-7.\n",
    "http.status_reason_mismatch": API + "* 202 Created — бронь сохранена.\n",
    "http.safe_method_changes_state": "# API\n\n## Изменение профиля\n\n`GET /profile/update` — изменяет адрес доставки.\n",
    "api.field_type_mismatch": ("# API\n\n## Запрос\n\n| Параметр | Тип |\n| --- | --- |\n| amount | integer |\n\n"
                                "## Ответ\n\n| Параметр | Тип |\n| --- | --- |\n| amount | string |\n"),
    "money.mixed_units": UNITS,
    "num.range_mismatch": "# Кредит\n\nВозраст заёмщика — от 21 до 65 лет.\n\nСкоринг допускает возраст от 21 до 70 лет.\n",
    "doc.empty_section": "# Сервис\n\n## Обработка ошибок\n\nTBD\n\n## Журнал\n\nЗапросы записываются.\n",
    "state.transition_conflict": "# Заказы\n\nCLOSED — конечный статус.\n\nЗаказ переводится из CLOSED в ACTIVE.\n",
}


@pytest.mark.parametrize("rule_id", sorted(POSITIVE))
def test_rule_evidence_passes_the_same_anchor_verification_as_model_citations(tmp_path, rule_id):
    """A rule whose own citation is too short or not verbatim would be silently rejected — it must anchor."""
    from reqsentinel.pipeline.verify import rule_finding

    document, candidates, _ = _rules(tmp_path, POSITIVE[rule_id])
    found = [candidate for candidate in candidates if candidate.rule_id == rule_id]
    assert found, f"{rule_id} did not fire on its positive control"
    for candidate in found:
        finding = rule_finding(document, candidate, {}, {})
        assert finding.anchored and finding.verification.value == "verified", (rule_id, finding.verification_notes)


def test_every_rule_has_a_positive_control():
    from reqsentinel.analysis.rules import RULE_IDS
    from reqsentinel.pipeline.run import RULE_COUNT

    assert set(POSITIVE) == set(RULE_IDS) and RULE_COUNT == len(RULE_IDS)  # a new rule must come with controls


# --------------------------------------------------------------------------- whole documents


def test_rules_stay_silent_on_the_clean_parts_of_the_test_fixture():
    document = load_document(FIXTURES / "loyalty_cashback.md")
    candidates, relations = run_rules(document, collect(document))
    assert candidates == []  # its defects are semantic (a limit set and cancelled), not mechanical
    assert [relation.consistent for relation in relations] == [True]  # 10 000 ₸ × 1 % = 100 ₸ is checked by code
