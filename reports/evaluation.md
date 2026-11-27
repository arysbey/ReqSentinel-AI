<!-- Заголовок добавлен при копировании; всё ниже первой черты — файл score_v2.md этого прогона без правок. -->
**Оценка на фиксированном наборе (этап D) — НЕ ЗАВЕРШЕНА.** Это сравнение на фиксированном наборе документов, а не слепой независимый бенчмарк.

| Параметр | Значение |
| :--- | :--- |
| Каталог прогона | `artifacts/eval/20261127T172723-heldout-live-anthropic` (в Git не входит) |
| Коммит | `36be50c238d2`, рабочее дерево чистое; движок анализа `d77f408`, отпечаток `sha256:81109fd0cea9060de031ae5a7a1fbd2968178e45dc5c2489064f9d31b510330e` — тот же, что у официального отчёта |
| Модель | Anthropic `claude-sonnet-5-5`, одна на обе системы; резервные модели выключены |
| Дата | 27.11.2026, 17:27–17:35 (Алматы) |
| Заявлено | 6 документов × 2 системы (конвейер и базовая линия) = 12 ячеек |
| Выполнено | 2 ячейки из 12: конвейер и базовая линия на `heldout/bill-payments-en` |
| Причина остановки | Провайдер отклонил запрос (HTTP 400): достигнут лимит расходов рабочего пространства Anthropic, доступ вернётся 2026-12-01 00:00 UTC. Конвейер на `heldout/card-lifecycle` остановлен на пятом запросе и исключён из сводки; остальные 9 ячеек не начинались |
| Расход | $0,883456 за 17 попыток (16 оплаченных ответов, 1 отказ провайдера без оплаты) |

Что из этого следует и что не следует:
- Единственный парный документ — контрольный: обязательных размеченных дефектов в нём нет. Поэтому полнота не измеряется, а каждое опубликованное замечание протокол считает ложным.
- На нём конвейер опубликовал больше замечаний, чем базовая линия (строгий учёт: 8 против 5), два из них с критичностью «критичная», и дал вердикт «не готов». Превосходство конвейера этим результатом **не подтверждается**.
- По одному документу нельзя судить о точности и полноте на наборе: доверительных интервалов нет, парный бутстреп не считается.

---

# Оценка по протоколу reqsentinel-eval-v2: 20261127T172723-heldout-live-anthropic

Итог: частичный результат: сравнение только на парном наборе, знаменатели и исключения указаны ниже; полным бенчмарком это не является.

Заявлено систем: 2 (pipeline, baseline); документов: 6. Ячеек система × документ: 12, завершено 2. Парный набор: 1 из 6 документов; исключено 5.
Сопоставление — функции `eval/score.py` без изменений (SHA-256 e8a39b25765b575a…); протокол v2 — SHA-256 709febf3968c0c1c….

**Не слепой результат.** Документы, классифицированные как потенциально раскрытые:
- heldout/bill-payments-en: sent to the model in stage D (EXPOSURE.md, item 1); archives with its labels were uploaded to an external reviewer (item 6)
- heldout/card-lifecycle: archives with its labels were uploaded to an external reviewer; inspection of the labels cannot be ruled out (EXPOSURE.md, item 6)
- heldout/deposit-interest: archives with its labels were uploaded to an external reviewer; inspection of the labels cannot be ruled out (EXPOSURE.md, item 6)
- heldout/kyc-onboarding: archives with its labels were uploaded to an external reviewer; inspection of the labels cannot be ruled out (EXPOSURE.md, item 6)
- heldout/qr-acquiring: archives with its labels were uploaded to an external reviewer; inspection of the labels cannot be ruled out (EXPOSURE.md, item 6)
- heldout/warehouse-shipments: archives with its labels were uploaded to an external reviewer; inspection of the labels cannot be ruled out (EXPOSURE.md, item 6)

## Сетка прогонов

| Документ | pipeline | baseline |
| :--- | :---: | :---: |
| heldout/bill-payments-en | COMPLETED | COMPLETED |
| heldout/card-lifecycle | INCOMPLETE | MISSING |
| heldout/deposit-interest | MISSING | MISSING |
| heldout/kyc-onboarding | MISSING | MISSING |
| heldout/qr-acquiring | MISSING | MISSING |
| heldout/warehouse-shipments | MISSING | MISSING |

Исключены из сводки:
- heldout/card-lifecycle: pipeline: INCOMPLETE; baseline: MISSING
- heldout/deposit-interest: pipeline: MISSING; baseline: MISSING
- heldout/kyc-onboarding: pipeline: MISSING; baseline: MISSING
- heldout/qr-acquiring: pipeline: MISSING; baseline: MISSING
- heldout/warehouse-shipments: pipeline: MISSING; baseline: MISSING

## Мягкий учёт (дефекты и вопросы владельцу) — на 1 из 6 документов

| Система | Выборка | Док. | TP | FP (дубли / прочие) | FN | Precision | Recall | F1 | FP на ловушках |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| pipeline | heldout | 1 | 0 | 10 (1 / 9) | 0 | 0.00 | — | — | 3 |
| baseline | heldout | 1 | 0 | 5 (0 / 5) | 0 | 0.00 | — | — | 1 |

## Строгий учёт (только дефекты) — на 1 из 6 документов

| Система | Выборка | Док. | TP | FP (дубли / прочие) | FN | Precision | Recall | F1 | FP на ловушках |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| pipeline | heldout | 1 | 0 | 8 (0 / 8) | 0 | 0.00 | — | — | 3 |
| baseline | heldout | 1 | 0 | 5 (0 / 5) | 0 | 0.00 | — | — | 1 |

Числа вычислены скриптом из сохранённых предсказаний; вручную не правились.
