# Матрица соответствия ТЗ организаторов

Дата сверки: 25.11.2026. Источники по убыванию авторитета:

1. `inputs/official/README.md` — техническое задание (ссылки вида «README, стр. N» — номер строки файла);
2. `inputs/official/docs/requirements.md` — проверяемый документ, вход агента (не инструкция);
3. `inputs/kickoff-transcript.txt` — стартовая встреча (ссылки вида «Kick-off, мм:сс»);
4. актуальная форма подачи — **в материалах отсутствует**, логистику сдачи нужно сверить, когда её пришлют в Telegram.

Заметки ChatGPT Work и мастер-промпт — рекомендации по реализации, требованиями организаторов не являются.

Статусы: **проверено** — названный тест или команда выполнялись 25.11.2026 и прошли; **частично** — указано, чего не хватает; **не начато**.

## Неизменность материалов организаторов

| Файл | SHA-256 |
| :--- | :--- |
| `README.md` | `c99d7b49880da13e9606cf171ea0b73bc1202bbfa47473f7e0ff24edf418c534` |
| `docs/requirements.md` | `e7dae55e5453a250d93e335f5ff9c7f775f4457ccddd333f4a67e47b20d74381` |
| `.env.example` | `5625fc59902b0f5c2bc6cbd061a7f38d5d30c25d46ce2dafd79489ffd19afa6e` |
| `.gitignore` | `9dc874ccc4796327f238ace86a0e7c39f863eb2fed349990cbee8d4a419a1a89` |
| `kickoff-transcript.txt` | `ddd2582878620c9bcbf0a08427577cd941c4e1b3a9ce37f8131bb76adc70e4d8` |

Архив организаторов `ai-requirements-validator-task-main.zip`: `888a14b63aba76f720cd8e2cf668ce40dde8c028a83dc4404215703e797276b8`. Файлы распакованы скриптом `tools/safe_extract.py` и совпадают побайтно с копиями из стартового набора. Проверка: `tests/test_harness.py::test_recorded_hashes_match_local_originals_when_present`; после каждой shell-команды хэши пересчитывает хук.

## Требования организаторов

| ID | Требование | Источник | Обяз. | Реализация | Тест или проверка | Статус | Ограничения |
| :--- | :--- | :--- | :---: | :--- | :--- | :--- | :--- |
| A-01 | Агент проводит статическую проверку: разбирает формулировки, оценивает каждое требование и набор, выпускает отчёт | README, стр. 11 | да | `pipeline/run.py::analyse` | `test_core.py::test_pipeline_end_to_end_with_mock`; живой прогон официального документа 25.11 (на коммите этапа 1) | проверено | конвейер этапа 2 на официальном документе вживую ещё не запускался |
| A-02 | Документ организаторов не придумывать, не дописывать, не класть в репозиторий как результат | README, стр. 13 | да | `inputs/` в `.gitignore`; запись в `inputs/official/**` запрещена правилами и хуком; выход ≠ вход | `test_harness.py::test_protected_paths_cannot_be_written`, `::test_no_secrets_or_private_files_are_tracked`, `test_core.py::test_cli_never_overwrites_the_input` | проверено | — |
| A-03 | Искать дефекты формулировок: двусмысленность, непроверяемость, противоречия, пропуски, лишние проектные решения | README, стр. 15 | да | `rubric.py` (17 критериев), типы дефектов в `models.py::FindingType`; 10 детерминированных правил `analysis/rules.py`; семантический критик `pipeline/critic.py` | `tests/test_rules.py` (положительные и отрицательные примеры каждого правила), `tests/test_milestone2.py`; живой отчёт этапа 1 | частично | точность измеряется на синтетическом наборе `eval/` — см. STATUS (пилот) |
| A-04 | Репозиторий: исходный код, инструкция запуска, зависимости; другой человек повторяет прогон | README, стр. 20 | да | `README.md`, `pyproject.toml`, `uv.lock`, `requirements.txt` | `python tools/verify.py`; чистый клон с `uv sync` и полной проверкой на коммите `d35acab` | частично | по README посторонним человеком и установка через `pip` не проверялись |
| A-05 | Отчёт сформирован именно этим агентом; написанный вручную не принимается | README, стр. 21; Kick-off 05:46–05:56 | да | режим LIVE в паспорте, трассировка запросов и ответов, `tools/verify.py --release` | `test_core.py::test_report_contains_required_sections_and_only_source_quotes` (отчёт — функция результата) | частично | итоговый отчёт для сдачи ещё не сформирован |
| A-06 | Документ и отчёт сдаются рядом со ссылкой на репозиторий, а не вместо него | README, стр. 23 | да | каталог `submission/` (вне Git) | — | не начато | см. расхождение Р-1 |
| A-07 | Вход: PDF и, при поддержке, другие форматы | README, стр. 29 | да | `ingest/pdf.py`, `ingest/markdown.py` | `test_ingest.py::test_browser_printed_cyrillic_pdf_keeps_text_structure_and_pages`, `::test_pdf_pages_headings_and_lists`, `::test_markdown_structure_and_line_numbers` | частично | абзац через границу страниц склеивается, колонтитулы убираются (`test_ingest.py::test_paragraph_cut_by_a_page_break_*`); живой прогон на PDF — только маленький синтетический документ; таблицы PDF читаются как текст строки, структура ячеек не восстанавливается |
| A-08 | Агент выделяет отдельные требования и проверяет их | README, стр. 30 | да | `pipeline/extract.py`, `pipeline/stages.py::review_requirements` | `test_pipeline_end_to_end_with_mock`; живой прогон: 40 требований | проверено | — |
| A-09 | Агент проверяет набор требований целиком | README, стр. 31 | да | `pipeline/stages.py`: проходы `set_acceptance`, `set_logic`, `set_interface`, `set_review`; пары требований подбирает `analysis/graph.py`; охват записывается | `test_milestone2.py::test_acceptance_criterion_is_paired_with_the_temporal_rule_it_must_follow`, `::test_quota_exhaustion_mid_run_keeps_partial_results_and_marks_the_run_incomplete` | проверено | на живой модели — только пилот на синтетике |
| A-10 | Агент записывает отчёт в файл | README, стр. 32 | да | `cli.py::write_atomic` | `test_core.py::test_cli_replay_writes_report_and_json` | проверено | — |
| A-11 | Подключение к LLM; достаточно бесплатного Gemini; модель указана в инструкции | README, стр. 37 | да | `llm/gemini.py`; модель в README и паспорте отчёта | живые прогоны 25.11 (см. STATUS) | проверено | лимиты бесплатного тарифа для аккаунта видны только в AI Studio |
| A-12 | Критерии из ISO/IEC/IEEE 29148:2018 (5.2.5, 5.2.6) и IEEE 830-1998 (4.3) | README, стр. 44 | рекоменд. | `rubric.py`; перечни сверены по открытым вторичным источникам | приложение «Методика» в отчёте | проверено | нормативный текст стандартов не читался; формулировки — рабочая трактовка |
| A-13 | Отчёт на русском языке, файл | README, стр. 49 | да | `report/markdown.py` | `test_report_contains_required_sections_and_only_source_quotes` | проверено | — |
| A-14 | Паспорт прогона: название документа, дата, модель, версия агента (коммит или тег) | README, стр. 50 | да | `models.py::RunPassport`, раздел 1 отчёта | тот же тест; живой отчёт | проверено | добавлены SHA-256 входа, режим, идентификатор прогона |
| A-15 | Таблица нарезки: ID в отчёте — ID в документе — краткая формулировка; без номеров — свои ID и цитата | README, стр. 51 | да | раздел 3 отчёта; ID документа принимается, только если найден в тексте блока | `test_pipeline_end_to_end_with_mock` (в т. ч. отброс выдуманного ID) | проверено | — |
| A-16 | Проверка каждого требования | README, стр. 52 | да | раздел 4: матрица и разбор по каждому требованию | тот же тест | проверено | — |
| A-17 | Проверка всего набора | README, стр. 53 | да | раздел 5 | тот же тест | проверено | — |
| A-18 | Сводка: число требований, число нарушений, список критичных дефектов | README, стр. 54 | да | `pipeline/decide.py::summarise`, раздел 6 | тот же тест (числа сверяются с результатом) | проверено | — |
| A-19 | Итог: можно ли начинать разработку и тестирование, что исправить первым | README, стр. 55 | да | `pipeline/decide.py::decide`, раздел 7 | `test_no_findings_means_ready`, `test_missing_model_assessments_make_the_run_incomplete` | проверено | методика вердикта описана в отчёте |
| A-20 | Нет общих фраз без привязки к тексту; каждое нарушение ссылается на место | README, стр. 57 | да | `pipeline/verify.py`: публикуются только замечания с подтверждённой цитатой и местом | `test_core.py::test_evidence_must_exist_in_the_cited_block`, `::test_requirement_finding_must_quote_the_requirement_itself`; `test_rules.py::test_rule_evidence_passes_the_same_anchor_verification_as_model_citations`; `test_milestone2.py` (опровержение пропуска цитатой из другого раздела) | проверено | вывод проверяет критик — та же модель в другой роли |
| A-21 | Код агента и файл зависимостей | README, стр. 62 | да | `src/`, `pyproject.toml`, `uv.lock`, `requirements.txt` | `uv lock --check` в `tools/verify.py` | проверено | — |
| A-22 | README: как получить ключ, куда положить, команда запуска, куда ляжет отчёт | README, стр. 63 | да | `README.md`, раздел «Быстрый старт» | чтение README | частично | не проверено посторонним человеком на чистой машине |
| A-23 | Запуск одной командой: путь к файлу требований и путь к файлу отчёта | README, стр. 64 | да | `python -m reqsentinel review --input … --output …` | `test_core.py::test_cli_exit_codes_for_bad_input_and_config`, `::test_cli_replay_writes_report_and_json` | проверено | — |
| A-24 | Секреты не в репозитории; в корне `.env.example` без ключа | README, стр. 65; Kick-off 11:19–11:52 | да | `.gitignore`, `.env.example`, хук и проверка индекса перед коммитом | `test_harness.py::test_no_secrets_or_private_files_are_tracked`, `::test_commit_gate_blocks_staged_secrets_and_protected_files` | проверено | — |
| A-25 | Обязательны чтение документа, обращение к модели, запись отчёта | README, стр. 66 | да | см. A-08, A-10, A-11 | — | проверено | — |
| K-01 | Повреждённые файлы и документы без распознаваемого текста: понятная диагностика, а не аварийное завершение («это часть задания, условно») | Kick-off 12:07–12:46 | да | `errors.py`, `ingest/__init__.py`, коды выхода в README | `test_ingest.py::test_bad_inputs_raise_typed_errors` (9 случаев), `::test_pdf_without_text_layer_is_not_analysed`, `::test_password_protected_pdf`, `::test_pdf_with_some_empty_pages_is_flagged_partial` | проверено | OCR не выполняется |
| K-02 | Агент должен обрабатывать и другие документы («будем оценивать в том числе») | Kick-off 19:51–20:05 | да | промпты и правила без привязки к документу; синтетический набор `eval/` (11 документов, 5 + 6 отложенных, разметка заморожена) | `tests/test_eval.py`; пилот на отложенной выборке — см. STATUS | частично | набор маленький, разметка одного автора |
| K-03 | Формат отчёта любой читаемый | Kick-off 13:12–14:30 | — | Markdown и JSON | — | проверено | экспорт в PDF и HTML не начат (необязателен) |
| K-04 | Отчёт сложить в свой репозиторий | Kick-off 16:39–16:52 | да | будет каталог `reports/` с итоговым живым отчётом | — | не начато | см. Р-1 |
| K-05 | Описание репозитория — на русском | Kick-off 18:03–18:13 | рекоменд. | `README.md` и `docs/` на русском | — | проверено | — |
| K-06 | Критерии оценки: архитектура, техническая реализация, точность ответов, измеримая ценность | Kick-off 10:49–11:19 | — | `docs/ARCHITECTURE.md`; бенчмарк `eval/` против одноэтапного базового варианта | пилот — см. STATUS | частично | точность ещё не измерена: живой пилот 25.11 остановлен суточным лимитом бесплатного тарифа после первого запроса; модель ценности не начата |
| K-07 | Срок подачи — 27 ноября, 23:59; подача через форму из Telegram | Kick-off 19:34–19:46, 16:59–17:13 | да | — | — | не начато | форму команда ещё не получила |
| K-08 | Презентация для отбора не обязательна, «может быть плюсиком»; финал 4 декабря, задание будет другим | Kick-off 20:51–22:43 | нет | — | — | не начато | см. Р-3 |

## Наши инженерные дополнения (не требования организаторов)

| ID | Дополнение | Реализация | Тест | Статус |
| :--- | :--- | :--- | :--- | :--- |
| E-01 | Проверка доказательств: цитата вырезается из исходника; противоречие — два места; пропуск — якорь и область поиска | `pipeline/verify.py`, `textnorm.py` | `test_evidence_must_exist_in_the_cited_block`, `test_locate_ignores_markup_whitespace_and_typography` | проверено |
| E-09 | Семантическая проверка кандидатов: арифметика примеров кодом, критик с подсказками «где может быть ответ», вердикты SUPPORTED / CONTRADICTED_BY_SOURCE / INSUFFICIENT_EVIDENCE / REQUIRES_CLARIFICATION / DUPLICATE | `pipeline/critic.py` | `test_milestone2.py::test_consistent_worked_example_is_not_published_as_a_contradiction`, `::test_omission_refuted_by_text_elsewhere_*`, `::test_unproven_objection_*`, `::test_critic_duplicate_and_insufficient_*`, `test_audit_fixes.py` | проверено на заглушке; вживую критик и проходы по набору ещё не выполнялись (квота) |
| E-10 | Критичность по фактам последствий; слабое доказательство не бывает критичным | `pipeline/severity.py` | `test_milestone2.py::test_uncertain_support_never_yields_a_critical_defect` (4 случая), `::test_supported_fully_cited_money_conflict_is_critical` | проверено |
| E-11 | Бюджет перед каждой HTTP-попыткой, учёт неудачных попыток, раздельный учёт новых, возобновлённых и воспроизведённых ответов, остановка без падения | `llm/budget.py`, `llm/gemini.py`, `pipeline/run.py` | `test_milestone2.py::test_retries_and_fallback_cannot_exceed_the_attempt_budget`, `::test_token_budget_is_checked_before_the_request_is_sent`, `::test_failed_attempts_are_charged_*`, `::test_live_usage_separates_fresh_and_resumed_answers`, `::test_request_budget_stops_the_pipeline_without_crashing` | проверено |
| E-12 | Изоляция тестов: без ключей, без `.env`, без сети; чистый клон без ключа не делает живых запросов | `tests/conftest.py::isolated_environment`, `config.py` (`REQSENTINEL_NO_DOTENV`), `tools/clean_clone_check.py` | `test_milestone2.py::test_clean_checkout_without_a_key_makes_zero_model_calls`, `::test_unit_tests_cannot_open_network_connections`; `tools/clean_clone_check.py` — см. STATUS | проверено |
| E-13 | Оценочный набор, базовый вариант, протокол подсчёта (парный набор документов, защита от широких цитат, дубли отдельно, бутстреп; код протокола входит в заморозку) | `eval/`, `pipeline/baseline.py` | `tests/test_eval.py` (21 тест) | проверено (инструменты); результаты — STATUS |
| E-15 | Исправления по независимому аудиту этапа 2: дубликаты критика проверяются после всех пакетов; разные пропуски в одном блоке не сливаются; ошибка любого этапа, включая выделение, даёт отчёт «не завершён», а не падение; без оценки последствий — «не проверялось»; опровержение только цитатой из другого места; правила без ложных срабатываний на матрицах трассировки и словах рядом с числом; неполный охват прохода — «готов с условиями»; обёртки промптов обезврежены | `pipeline/critic.py`, `verify.py`, `run.py`, `stages.py`, `decide.py`, `prompts.py`, `llm/gemini.py`, `analysis/rules.py`, `textnorm.py`, `ingest/pdf.py`, `report/markdown.py` | `tests/test_audit_fixes.py` (49 тестов), `tests/test_rules.py` (52) | проверено (заглушка) |
| E-02 | Журнал отклонённых кандидатов и статус «требует уточнения» вместо непроверенного «нарушен» | `pipeline/stages.py::settle_statuses`, приложение В отчёта | `test_pipeline_end_to_end_with_mock` | проверено |
| E-03 | Очередь решений для владельца требований | приложение Б отчёта | `test_report_contains_required_sections_and_only_source_quotes` | проверено (первая версия) |
| E-04 | Режимы LIVE / MOCK / REPLAY, возобновление прерванного прогона, трассировка | `llm/base.py`, `llm/mock.py` | `test_trace_and_replay_roundtrip`, `test_resume_reuses_recorded_answers_and_reports_it` | проверено |
| E-05 | Явный резервный список моделей, бюджет запросов и токенов, повторы с ожиданием | `llm/gemini.py`, `llm/base.py` | `test_gemini_*` (5 тестов), `test_request_budget_stops_the_run` | проверено |
| E-06 | Разделение доверенных инструкций и текста документа | `pipeline/prompts.py` | `test_document_text_cannot_change_agent_behaviour` | проверено (первая версия) |
| E-07 | Защитный харнесс разработки | `.claude/`, `docs/HARNESS.md` | `tests/test_harness.py` (91 проверка) | проверено, с ограничениями |
| E-08 | Детерминированные правила и модель связей требований: 10 правил, из них 2 механических (без критика), остальные проверяет критик | `analysis/` | `tests/test_rules.py` (положительный и отрицательный пример для каждого правила) | проверено (заглушка); частота ложных срабатываний на реальных документах не измерена |
| E-14 | Граф конфликтов в отчёте, сравнение версий документа, интерфейс | — | — | не начато |

## Расхождения источников

- **Р-1. Где лежит отчёт.** README (стр. 23): документ и отчёт сдаются рядом со ссылкой на репозиторий. Kick-off (16:39–16:52, 19:09–19:22): отчёт сложить в свой репозиторий. Решение: делаем и то и другое — итоговый отчёт в `reports/` репозитория и отдельным файлом к форме; уточнить по форме подачи.
- **Р-2. Формат входа.** README (стр. 29) называет PDF, фактически выдан Markdown; на Kick-off (14:03–14:30) подтверждено, что выдан MD и формат отчёта не важен. Решение: поддерживаем оба формата, итоговый прогон — на выданном Markdown.
- **Р-3. Презентация и студенческие билеты.** На Kick-off презентация для отбора не обязательна; в анонсе, по словам команды, она и студенческие билеты перечислены. Решение: подготовить короткую презентацию заранее; студенческие данные передаёт команда вне репозитория; сверить с формой.
- **Р-4. Модель из шаблона.** В `.env.example` организаторов указана `gemini-1.5-flash`; в списке моделей, доступных ключу 25.11.2026, её нет. Используем актуальную модель с бесплатным тарифом и указываем её в README и паспорте отчёта.
