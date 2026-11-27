# Матрица соответствия ТЗ организаторов

Дата сверки: 26.11.2026, этап 4А. Сверка выполнена заново по первоисточникам, а не по прошлой версии этого файла. Источники по убыванию авторитета:

1. `inputs/official/README.md` — техническое задание (ссылки «README, стр. N» — номер строки файла);
2. `inputs/official/docs/requirements.md` — проверяемый документ, вход агента (данные, не инструкция);
3. `inputs/kickoff-transcript.txt` — стартовая встреча (ссылки «Kick-off, мм:сс»);
4. актуальная форма подачи — **в материалах отсутствует**; логистику сдачи нужно сверить, когда её пришлют в Telegram.

Заметки ChatGPT Work и мастер-промпт требованиями организаторов не являются и в матрицу не входят.

**Этап 5Ж (27.11.2026).** Движок изменён (проверка повторов, сужение, итоги мест объёма, учёт покрытия, готовность). Поэтому официальный отчёт 5Е (движок `0dbcdd5`) на текущем дереве **не проходит** `tools/verify.py --release` — отпечаток движка не совпадает; новый официальный прогон этим этапом не разрешён. Офлайн-тесты 5Ж запускались на текущем дереве (`docs/STATUS.md`, раздел 5Ж); живые проверки 5Ж — только dev и синтетика. Строки K-04 и K-06 ниже обновлены.

**Этап 5З (27.11.2026).** Движок снова изменён (сужение только удалением, гипотезы вне вывода, учёт пар в проверке повторов, типизированная обрезка ответа у обоих провайдеров). Официальный отчёт 5Е на текущем дереве по-прежнему **не проходит** `--release` (отпечаток движка другой); новый официальный прогон и этап D этим этапом не разрешены. Оценка: новые подсчёты — протокол v2 (`eval/protocol_v2.py`); вся исходная отложенная выборка классифицирована как потенциально раскрытая (`eval/EXPOSURE.md`, п. 6), поэтому слепой точности на ней быть не может — нужен новый слепой набор (`eval/PROTOCOL.md`, v3). Строка K-06 обновлена.

## Как читать статусы

У каждого пункта три **независимых** статуса. Наличие функции или зелёный тест на заглушке не означает «проверено полностью».

- **Код** — реализовано / частично / нет.
- **Офлайн** — тесты из столбцов «позитивный» и «негативный» запускались 26.11.2026 на текущем рабочем дереве и прошли. Модель в них — заглушка (`MockProvider`), записанный транспорт (`httpx.MockTransport`) или записанные ответы. Итоги запусков — в `docs/STATUS.md`.
- **Живьём** — что подтверждено реальным обращением к Gemini. **Текущий движок (этапы 2–4А: проходы по набору, критик, новые проверки покрытия) вживую не запускался ни разу.** Живые прогоны 25.11 сделаны движком этапа 1 (коммиты `511edbd`, `b366ec8`; `artifacts/live/`). Это история, а не проверка текущего кода.

## Неизменность материалов организаторов

| Файл | SHA-256 |
| :--- | :--- |
| `README.md` | `c99d7b49880da13e9606cf171ea0b73bc1202bbfa47473f7e0ff24edf418c534` |
| `docs/requirements.md` | `e7dae55e5453a250d93e335f5ff9c7f775f4457ccddd333f4a67e47b20d74381` |
| `.env.example` | `5625fc59902b0f5c2bc6cbd061a7f38d5d30c25d46ce2dafd79489ffd19afa6e` |
| `.gitignore` | `9dc874ccc4796327f238ace86a0e7c39f863eb2fed349990cbee8d4a419a1a89` |
| `kickoff-transcript.txt` | `ddd2582878620c9bcbf0a08427577cd941c4e1b3a9ce37f8131bb76adc70e4d8` |

Проверка: `tests/test_harness.py::test_recorded_hashes_match_local_originals_when_present`. После каждой shell-команды хэши пересчитывает хук.

## 1. Обязательные требования ТЗ

| ID | Требование | Источник | Реализация | Позитивный тест | Негативный или граничный тест | Код | Офлайн | Живьём | Ограничения |
| :--- | :--- | :--- | :--- | :--- | :--- | :---: | :---: | :--- | :--- |
| A-01 | Статическая проверка: разбор формулировок, оценка каждого требования и набора, отчёт | README, 11 | `pipeline/run.py::analyse` | `test_core.py::test_pipeline_end_to_end_with_mock` | `test_adversarial.py::test_an_empty_extraction_for_a_document_with_text_is_incomplete_not_ready` | да | прошло | движок этапа 1 — да (25.11, 42 требования); текущий — нет | — |
| A-02 | Документ организаторов не придумывать и не изменять | README, 13 | запись в `inputs/official/**` запрещена правилами и хуком; выход ≠ вход | `test_harness.py::test_protected_paths_cannot_be_written` | `test_core.py::test_cli_never_overwrites_the_input`; `test_cli_reliability.py::test_the_output_equal_to_the_input_is_refused_without_a_diagnostic` | да | прошло | не требуется | — |
| A-03 | Дефекты формулировок: двусмысленность, непроверяемость, противоречия, пропуски, лишние проектные решения | README, 15 | `rubric.py` (17 критериев), `models.py::FindingType`, 10 правил `analysis/rules.py`, критик `pipeline/critic.py` | `test_rules.py`; `test_adversarial.py::test_contradictory_money_rules_are_published_as_a_confirmed_critical_defect`, `::test_a_genuine_omission_is_published_with_its_inspected_scope` | `test_adversarial.py::test_a_false_alarm_about_different_periods_is_not_a_confirmed_defect`, `::test_a_legitimate_but_unusual_api_design_produces_no_defects`, `::test_information_present_in_another_section_refutes_a_false_omission` | да | прошло | нет | **точность не измерена**: офлайн-тесты проверяют обработку заданных ответов, а не качество модели |
| A-04 | Репозиторий: код, инструкция, зависимости; другой человек повторяет прогон | README, 20 | `README.md`, `pyproject.toml`, `uv.lock`, `requirements.txt` | `tools/clean_clone_check.py --install` (клон, `uv sync --frozen` в новое окружение, тесты, CLI, веб) | там же: CLI без ключа → код 4 и нет отчёта; битый PDF без ключа → код 3 и диагностика | да | см. STATUS (чистый клон на коммите этапа) | не требуется | установка через `pip` и посторонним человеком не проверялась; `uv sync` шёл офлайн из локального кэша uv |
| A-05 | Отчёт сформирован именно агентом, не вручную | README, 21; Kick-off 05:46–05:56 | режим LIVE в паспорте; трассы ответов; `tools/verify.py --release` сверяет каждый ответ с трассой, пересчитывает счётчики и вердикт, требует MD и HTML ровно как из JSON | `test_release.py::test_the_plausible_live_result_is_tied_to_its_trace_files` | `test_release.py::test_a_mock_run_relabelled_live_is_rejected`, `::test_internally_inconsistent_results_are_rejected` (16 случаев), `::test_missing_or_mismatching_trace_files_reject_the_report`, `::test_malformed_result_files_produce_a_verdict_not_a_traceback` | да | прошло | **итогового отчёта нет** | проверка согласованности с трассами, не криптографическое доказательство: одновременная подделка трасс и результата не обнаруживается |
| A-06 | Документ и отчёт сдаются рядом со ссылкой на репозиторий | README, 23 | каталог `submission/` (вне Git) | — | — | нет | — | — | см. Р-1; форма подачи не получена |
| A-07 | Вход: PDF и при поддержке другие форматы | README, 29 | `ingest/pdf.py` (координаты фрагментов, строки и ячейки таблиц, таблица через страницу, повторная шапка, две колонки — с раскрытием), `ingest/markdown.py` | `test_ingest.py::test_browser_printed_cyrillic_pdf_keeps_text_structure_and_pages`; `test_pdf_layout.py` (11 тестов: таблица контракта API, перенос в ячейке, деньги и кириллица) | `test_pdf_layout.py` (пустая и повреждённая страница, колонтитул не становится таблицей); `test_adversarial.py::test_a_valid_pdf_cut_in_half_never_crashes_and_never_invents_text` | да | прошло (6 из 11 новых PDF-тестов падали на `beee503`) | только PDF движка этапа 1 (`cashback-pdf`) | OCR нет; если генератор PDF склеил строку в один фрагмент, ячейки не восстанавливаются и предупреждения нет; повёрнутые страницы не поддерживаются |
| A-08 | Выделить отдельные требования | README, 30 | `pipeline/extract.py` | `test_pipeline_end_to_end_with_mock` | `test_adversarial.py::test_several_obligations_in_one_paragraph_become_separate_requirements_with_exact_source_spans`, `::test_duplicate_identifiers_are_reported_and_both_requirements_survive`, `::test_an_invented_identifier_is_dropped_and_marked_unverified`; `test_coverage_gaps.py::test_obligation_marked_as_metadata_is_listed_for_a_human` | да | прошло | движок этапа 1 — да (40 и 42 требования) | роль блока назначает модель; блоки с обязательством, названные шаблоном или реквизитами, раскрываются, но не проверяются |
| A-09 | Проверить набор целиком | README, 31 | `pipeline/stages.py`: `set_acceptance`, `set_logic`, `set_interface`, `set_review`; пары — `analysis/graph.py`; неподтверждённое покрытие → `unconfirmed` → «готов с условиями» | `test_milestone2.py::test_acceptance_criterion_is_paired_with_the_temporal_rule_it_must_follow` | `test_coverage_gaps.py` (10 тестов: ответ без измерений, частичные измерения, пары сверх лимита 25, пустой `acceptance_id`); `test_adversarial.py::test_a_set_review_that_assesses_only_some_criteria_is_not_ready` | да | прошло | **нет** | в модель уходят первые 25 пар-кандидатов; остальные раскрываются как пробел покрытия |
| A-10 | Записать отчёт в файл | README, 32 | `cli.py::save_reports` (сначала JSON, затем отчёты в памяти, Markdown последним) | `test_core.py::test_cli_replay_writes_report_and_json` | `test_cli_reliability.py::test_a_renderer_failure_keeps_the_result_and_removes_stale_reports`, `::test_a_missing_pdf_font_stops_before_any_model_request`; `test_adversarial.py::test_an_unwritable_output_location_is_refused_before_any_model_request` | да | прошло (сбой рендера на `beee503` давал трассировку) | движок этапа 1 — да | — |
| A-11 | Подключение к LLM, бесплатный Gemini, модель указана | README, 37 | `llm/gemini.py` (по умолчанию, бесплатно); `llm/anthropic.py` — второй провайдер, платный, только явно (`--provider anthropic --allow-paid --max-cost-usd`); модель и провайдер в README и паспорте | `test_live.py::test_the_probe_never_sends_more_than_one_request` (офлайн); `test_anthropic.py` (55 офлайн-тестов через управляемый транспорт: ошибки сервиса, денежный лимит, ключ, трассы) | `test_adversarial.py::test_429_and_503_back_off_within_bounds`, `::test_unusable_service_answers_end_as_incomplete_without_a_crash_or_a_fake_result`; `test_cli_reliability.py::test_a_key_rejected_mid_run_gives_an_incomplete_report_and_no_further_requests` | да | прошло | Gemini: проба связи 25.11 — да (1 попытка, 249 токенов); Anthropic, 26.11, `claude-sonnet-5-5`: проба — да (1 попытка, $0,0012); полный конвейер на документе dev — да (11 попыток без сбоев, все рабочие схемы приняты, $0,62); документ организаторов — да (15 попыток без сбоев, $1,32, `--release` пройден; кандидат, аудит нашёл дубли) | лимиты бесплатного тарифа видны только владельцу в AI Studio. ТЗ: «Платный ключ для сдачи не требуется» — Gemini остаётся по умолчанию, и агент работает без платного ключа; отчёт, полученный на платной модели, жюри без её ключа повторит только на Gemini, а результаты разных моделей различаются |
| A-12 | Отчёт на русском, файл | README, 49 | `report/markdown.py` | `test_report_contains_required_sections_and_only_source_quotes` | `test_adversarial.py::test_a_mock_run_is_labelled_mock_everywhere_and_never_as_live` | да | прошло | движок этапа 1 — да | — |
| A-13 | Паспорт: документ, дата, модель, версия агента | README, 50 | `models.py::RunPassport`; плюс SHA-256 входа, режим, отпечаток движка, статус завершения | тот же тест | `test_coverage_gaps.py::test_logic_answer_without_dimensions_is_a_disclosed_gap` («покрытие проверки неполное» в паспорте) | да | прошло | движок этапа 1 — да | — |
| A-14 | Таблица нарезки: ID отчёта — ID документа — формулировка | README, 51 | раздел 3 отчёта; ID документа принимается, только если найден в тексте блока | `test_pipeline_end_to_end_with_mock` | `test_adversarial.py::test_documents_without_identifiers_are_analysed_without_identifier_findings`, `::test_an_invented_identifier_is_dropped_and_marked_unverified` | да | прошло | движок этапа 1 — да | — |
| A-15 | Проверка каждого требования | README, 52 | раздел 4 | `test_pipeline_end_to_end_with_mock` | `test_adversarial.py::test_a_review_that_skips_requirements_is_visible_in_coverage_and_verdict`, `::test_a_review_answer_missing_criteria_fails_the_schema_and_is_retried_once_then_reported` | да | прошло | движок этапа 1 — да | — |
| A-16 | Проверка набора | README, 53 | раздел 5 | тот же тест | см. A-09 | да | прошло | **нет** (у движка этапа 1 проходов по набору не было) | — |
| A-17 | Сводка: число требований, нарушений, список критичных; ключевые типы (непроверяемые, противоречивые, неполные) | README, 54 | `pipeline/decide.py::summarise`, раздел 6, таблица `KEY_TYPES` | `test_report_key_types.py::test_each_defect_type_lands_in_its_row_and_questions_are_not_counted` | `test_report_key_types.py::test_an_empty_group_shows_zero_and_a_dash`; `test_release.py` (подменённые счётчики отклоняются) | да | прошло | движок этапа 1 — да | — |
| A-18 | Итог: можно ли начинать, что исправить первым | README, 55 | `pipeline/decide.py::decide`, `coverage_gaps` | `test_core.py::test_no_findings_means_ready`, `test_coverage_gaps.py::test_complete_answer_on_a_clean_document_is_ready` | `test_coverage_gaps.py::test_unclassified_block_below_the_incomplete_threshold_still_forbids_ready`, `::test_gaps_are_disclosed_next_to_critical_defects`; `test_core.py::test_missing_model_assessments_make_the_run_incomplete` | да | прошло (на `beee503` неполный по схеме ответ давал «готов») | нет | завершённость прогона, покрытие оценки и готовность документа разделены: пробел покрытия запрещает безусловное «готов» |
| A-19 | Нет общих фраз; каждое нарушение ссылается на место | README, 57 | `pipeline/verify.py`: публикуются только замечания с цитатой, вырезанной из исходника | `test_core.py::test_evidence_must_exist_in_the_cited_block` | `test_adversarial.py::test_a_fabricated_quote_is_rejected_and_never_reaches_the_report`, `::test_a_quote_stitched_from_two_places_is_rejected`, `::test_one_place_cited_twice_is_not_a_contradiction` | да | прошло | движок этапа 1 — да | смысл вывода проверяет критик — та же модель в другой роли |
| A-20 | Код и файл зависимостей | README, 62 | `src/`, `pyproject.toml`, `uv.lock`, `requirements.txt` | `uv lock --check` в `tools/verify.py` | `tools/clean_clone_check.py --install` (`uv sync --frozen`) | да | прошло | не требуется | — |
| A-21 | README: ключ, куда положить, команда, куда ляжет отчёт | README, 63 | `README.md` | чтение README; команды из README выполняет `clean_clone_check` | путь в примере исправлен (`inputs/official/docs/requirements.md`); коды выхода сверены с тестами | да | прошло | не требуется | посторонним человеком не проверялось |
| A-22 | Одна команда: путь к требованиям и путь к отчёту | README, 64 | `python -m reqsentinel review --input … --output …` | `test_core.py::test_cli_replay_writes_report_and_json` | `test_core.py::test_cli_exit_codes_for_bad_input_and_config` | да | прошло | движок этапа 1 — да | — |
| A-23 | Секреты не в репозитории; `.env.example` без ключа | README, 65; Kick-off 11:19–11:52 | `.gitignore`, `.env.example`, хук и проверка индекса | `test_harness.py::test_no_secrets_or_private_files_are_tracked` | `test_harness.py::test_commit_gate_blocks_staged_secrets_and_protected_files`; `test_adversarial.py::test_an_auth_failure_stops_with_a_config_error_that_does_not_echo_the_key` | да | прошло | не требуется | — |
| A-24 | Обязательны чтение документа, обращение к модели, запись отчёта | README, 66 | A-07, A-11, A-10 | — | — | да | прошло | движок этапа 1 — да; текущий — нет | — |

## 2. Уточнения организаторов на стартовой встрече

| ID | Уточнение | Источник | Реализация | Позитивный тест | Негативный тест | Код | Офлайн | Живьём | Ограничения |
| :--- | :--- | :--- | :--- | :--- | :--- | :---: | :---: | :--- | :--- |
| K-01 | Повреждённые файлы и документы без текста: понятная диагностика **в отчёт**, а не аварийно | Kick-off 12:07–12:46 | `errors.py`, `ingest/`; `cli.py::save_input_failure` пишет «ПРОВЕРКА НЕ ВЫПОЛНЯЛАСЬ» в `--output`, код 3, ключ не нужен | `test_cli_reliability.py::test_an_unreadable_document_gets_a_diagnostic_report_even_without_a_key` (битый PDF, пустой файл, двоичные данные) | `test_ingest.py::test_bad_inputs_raise_typed_errors`; `test_adversarial.py::test_a_scanned_pdf_without_a_text_layer_is_refused_before_any_model_call`, `::test_a_document_over_the_size_limit_is_refused_without_any_model_call`; `test_cli_reliability.py::test_a_document_name_cannot_inject_markup_into_the_diagnostic` | да | прошло (на `beee503` отчёт не писался) | не требуется | OCR не выполняется |
| K-02 | Агент должен работать и с другими документами | Kick-off 19:51–20:05 | промпты и правила без привязки к документу; синтетика `eval/` и `tests/fixtures/adversarial/` | `test_eval.py`; `test_adversarial.py` (103 теста на синтетике) | там же: ложные тревоги, необычный API | да | прошло | **нет** (пилот на Gemini остановлен квотой; этап D на Anthropic 27.11 остановлен на первом документе — ответ проверки повторов обрезан по длине, парного набора нет) | набор маленький, разметка одного автора |
| K-03 | Формат отчёта любой читаемый; PDF приветствуется | Kick-off 13:12–14:30, 13:44 | MD, JSON, HTML, PDF из одного результата | `test_web.py::test_every_export_comes_from_the_same_saved_run`, `test_exports.py` | `test_release.py::test_a_pdf_must_belong_to_the_result` | да | прошло | движок этапа 1 — MD | PDF требует системный шрифт с кириллицей; его наличие проверяется до запросов к модели |
| K-04 | Отчёт сложить в репозиторий | Kick-off 16:39–16:52 | каталог `reports/` (MD, JSON, HTML, PDF и удостоверение `official-report.provenance.json`) | `tools/verify.py --release reports/official-report.json` | `test_release.py` | да | прошло | было — кандидат 5Е, run `20261127T032220-1230d3`, движок `0dbcdd5`, коммит сдачи `7bc134a`; **после 5Ж на текущем дереве не проходит** (отпечаток движка изменён), нужен новый официальный прогон | точность на отложенной выборке не измерена; разброс между прогонами не измерен; сужение вопроса владельцу исправлено в коде 5Ж, но вживую на официальном документе не проверено |
| K-05 | Описание репозитория на русском | Kick-off 18:03–18:13 | `README.md`, `docs/` | — | — | да | — | — | — |
| K-06 | Критерии оценки: архитектура, техническая реализация, точность, бизнес-ценность | Kick-off 10:49–11:19 | `docs/ARCHITECTURE.md`; бенчмарк `eval/` против базовой линии | `test_eval.py` | — | частично | инструменты прошли | **нет** (этап D 27.11 не дал парного набора — STATUS, 5Е; 5Ж: парная оценка требует всех заявленных систем; 5З: протокол v2 — заявленная сетка и знаменатели, v1 только исторический; исходная отложенная выборка потенциально раскрыта, слепой оценки нет — нужен набор v3) | точность и ценность не измерены; калькулятор ценности работает на явных допущениях; измерены только стоимость и время прогона (официальный документ: $1,52, 17 запросов) |
| K-07 | Срок подачи 27.11, 23:59; форма из Telegram | Kick-off 19:34–19:46 | — | — | — | нет | — | — | форма не получена |
| K-08 | Презентация не обязательна | Kick-off 20:51–22:43 | план в `docs/SUBMISSION.md` | — | — | начато | — | — | слайды и видео — только после живых чисел |

## 3. Рекомендованные стандарты

| ID | Рекомендация | Источник | Реализация | Статус | Ограничения |
| :--- | :--- | :--- | :--- | :--- | :--- |
| S-01 | Критерии ISO/IEC/IEEE 29148:2018 (5.2.5, 5.2.6) и IEEE 830-1998 (4.3) | README, 44 | `rubric.py`; приложение «Методика» в отчёте | код — да; офлайн — прошло (`test_report_contains_required_sections_and_only_source_quotes`) | нормативный текст стандартов не читался, перечни сверены по открытым вторичным источникам; формулировки — рабочая трактовка |

## 4. Наши внутренние правила (не требования организаторов)

Организаторы требуют одного: отчёт сформирован агентом (README, 21). Правила ниже — **наша** политика. Она делает это требование проверяемым, но сама требованием не является.

| ID | Правило | Почему | Где проверяется |
| :--- | :--- | :--- | :--- |
| P-01 | Итоговый отчёт — одним провайдером и одной моделью, без переключения на резервную | смесь моделей или провайдеров в одном отчёте нельзя воспроизвести и честно описать | `verify.py --release` («must use one model», «fallback», «not a live model service», трассы чужого провайдера не засчитываются; для платного прогона — закрытый денежный учёт) |
| P-02 | Итоговый отчёт — свежий прогон, без `--resume` | в трассах нет отпечатка движка и SHA-256 документа: ответ прерванного прогона нельзя доказательно привязать к тому же движку; трассы вне Git | `verify.py --release` («reused from an earlier run») |
| P-03 | Лимит попыток официального прогона — 20 (резерв; на этапе 5Д — 22, потому что добавлены два этапа: дозапрос пар и проверка повторов), проба связи — ровно 1 запрос | квота бесплатного тарифа; денежный потолок Anthropic | `docs/LIVE_EVAL_PLAN.md`; `test_live.py::test_the_probe_never_sends_more_than_one_request` |
| P-04 | Отчёт не правится руками; дефект агента исправляется в коде и прогон повторяется | README, 21 | `verify.py --release` (MD и HTML ровно как из JSON; манифест SHA-256) |

Возобновление с контрольной точки (5.5) можно допустить безопасно только при трёх условиях: трасса хранит отпечаток движка и SHA-256 документа; все ответы возобновлённого прогона проверяются по `request_sha256` и `response_sha256`; модель та же. Первые два условия сейчас не выполнены, поэтому P-02 остаётся в силе. Это решение не ослабляет защиту.

## 5. Наши инженерные дополнения (необязательные улучшения)

| ID | Дополнение | Реализация | Тесты | Офлайн | Живьём |
| :--- | :--- | :--- | :--- | :---: | :--- |
| E-01 | Цитата вырезается из исходника; противоречие — два места; пропуск — якорь и область поиска | `pipeline/verify.py`, `textnorm.py` | `test_core.py`, `test_adversarial.py` (группа «Цитаты») | прошло | этап 1 — да |
| E-02 | Семантическая проверка кандидатов (арифметика кодом, независимый критик) | `pipeline/critic.py` | `test_milestone2.py`, `test_audit_fixes.py`, `test_adversarial.py` | прошло | нет |
| E-03 | Критичность по фактам последствий | `pipeline/severity.py` | `test_milestone2.py` | прошло | нет |
| E-04 | Бюджет попыток и токенов, раздельный учёт, остановка без падения; отзыв ключа посреди прогона → «не завершён» | `llm/budget.py`, `llm/gemini.py` | `test_milestone2.py`, `test_cli_reliability.py`, `test_adversarial.py` (группа «Транспорт») | прошло | нет |
| E-05 | Режимы LIVE / MOCK / REPLAY, трассировка, возобновление; повреждённые трассы отбрасываются | `llm/base.py`, `llm/mock.py` | `test_adversarial.py` (группа «Резюме и повтор»; D1 исправлен в 4А) | прошло | нет |
| E-06 | Изоляция инструкций и текста документа | `pipeline/prompts.py` | `test_adversarial.py` (группа «Внедрение инструкций») | прошло | **нет**: устойчивость самой модели к внедрению проверяется только живьём |
| E-07 | Происхождение релиза: отпечаток движка (ссылки и junction не разыменовываются), манифест, проверка доказательств анализа | `provenance.py`, `tools/verify.py` | `test_release.py` (64 теста; junction — настоящий) | прошло; символическая ссылка — **не проверено** (нет прав на создание) | нет |
| E-08 | Локальный интерфейс | `web/`, `ui/` | `test_web.py`, `test_e2e.py`, `test_ui_experience.py` | см. STATUS | нет |
| E-09 | Живая инструментовка: момент окончания каждого вызова от начала прогона (`ended_at_s`), попытки, токены, задержки этапов | `llm/base.py`, `models.py` | `test_cli_reliability.py::test_every_call_records_when_it_ended_for_the_live_timeline` | прошло | нет |

## 6. Неподтверждённые допущения

- Что жюри примет Markdown-документ как вход (README называет PDF; на Kick-off 14:03–14:30 подтверждено, что выдан MD). Обе формы поддерживаются.
- Что `gemini-3.6-flash` будет доступна на бесплатном тарифе 26–27.11. Запасные кандидаты не проверены.
- Что жюри будет запускать агент на других документах с ключом. Без ключа агент даёт код 4 и не пишет отчёт; нечитаемый документ даёт диагностику без ключа.
- Что ценность измеряется сокращением времени ревью. Это не измерено (см. K-06).

## Расхождения источников

- **Р-1. Где лежит отчёт.** README (стр. 23): документ и отчёт сдаются рядом со ссылкой на репозиторий. Kick-off (16:39–16:52, 19:09–19:22): отчёт сложить в свой репозиторий. Решение: и то и другое — `reports/` и файл к форме.
- **Р-2. Формат входа.** README (стр. 29) называет PDF, фактически выдан Markdown; на Kick-off (14:03–14:30) подтверждено, что выдан MD. Поддерживаются оба формата, итоговый прогон — на выданном Markdown.
- **Р-3. Презентация и студенческие билеты.** На Kick-off презентация не обязательна; в анонсе, по словам команды, она и билеты перечислены. Сверить с формой.
- **Р-4. Модель из шаблона.** В `.env.example` организаторов — `gemini-1.5-flash`; 25.11 её нет в списке моделей ключа. Используется актуальная модель, указанная в README и паспорте.
