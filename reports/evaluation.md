<!-- Заголовок добавлен при копировании; всё ниже первой черты — файл score_v2.md объединённой сетки без правок. -->
**Оценка на фиксированном наборе (этап D) — завершена: 12 ячеек из 12.** Это сравнение на фиксированном наборе документов, а не слепой независимый бенчмарк: набор классифицирован как раскрытый.

| Параметр | Значение |
| :--- | :--- |
| Объединённая сетка | `artifacts/eval/20261127T175000-heldout-live-anthropic-combined` (в Git не входит); состав ячеек заявлен в `declaration.json` до продолжения и до подсчёта |
| Сегмент 1 | `artifacts/eval/20261127T172723-heldout-live-anthropic`, коммит `36be50c`, 17:27–17:35: пара `bill-payments-en`; на втором документе провайдер остановил прогон (лимит расходов рабочего пространства Anthropic) |
| Сегмент 2 | `artifacts/eval/20261127T175000-heldout-live-anthropic-continuation`, коммит `2b99f2a`, 17:56–18:25: остальные десять ячеек. Конвейер по `card-lifecycle` возобновлён штатно: 4 ответа с точно совпавшим хэшем запроса взяты из записи сегмента 1, 7 запрошены заново |
| Движок | `d77f408`, отпечаток `sha256:81109fd0cea9060de031ae5a7a1fbd2968178e45dc5c2489064f9d31b510330e` — исторический движок кандидата 5К; после результатов не менялся. Официальный отчёт в `reports/` выпущен другим движком (5Р, `73a5570`): эти числа к нему не относятся |
| Модель | Anthropic `claude-sonnet-5-5`, одна на обе системы; резервные модели выключены |
| Расход | $4,076176: сегмент 1 — $0,883456, проба доступа — $0,001224, сегмент 2 — $3,191496 |

Главное, без смягчений:
- **Базовая линия (один запрос к той же модели) на этом наборе точнее конвейера.** Строгий учёт: F1 0,60 против 0,51; мягкий: 0,60 против 0,43. Разность F1 в мягком учёте значима (95 % интервал парного бутстрепа целиком ниже нуля), в строгом интервал задевает ноль.
- Полнота у обеих систем высокая (конвейер 22 из 23, базовая линия 23 из 23). Единственный «пропуск» конвейера по смыслу найден, но замечание процитировало слишком много мест и не прошло правило протокола о широте цитат.
- Конвейер публикует заметно больше лишних по разметке замечаний (42 против 30 в строгом учёте) и на контрольном документе без размеченных дефектов дал вердикт «не готов».
- Набор из шести синтетических документов одного автора; результат не переносится на реальные документы без новой проверки.

---

# Оценка по протоколу reqsentinel-eval-v2: 20261127T175000-heldout-live-anthropic-combined

Итог: полный результат: все заявленные системы завершили все заявленные документы.

Заявлено систем: 2 (pipeline, baseline); документов: 6. Ячеек система × документ: 12, завершено 12. Парный набор: 6 из 6 документов; исключено 0.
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
| heldout/card-lifecycle | COMPLETED | COMPLETED |
| heldout/deposit-interest | COMPLETED | COMPLETED |
| heldout/kyc-onboarding | COMPLETED | COMPLETED |
| heldout/qr-acquiring | COMPLETED | COMPLETED |
| heldout/warehouse-shipments | COMPLETED | COMPLETED |

## Мягкий учёт (дефекты и вопросы владельцу) — на 6 из 6 документов

| Система | Выборка | Док. | TP | FP (дубли / прочие) | FN | Precision | Recall | F1 | FP на ловушках |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| pipeline | heldout | 6 | 22 | 57 (1 / 56) | 1 | 0.28 | 0.96 | 0.43 | 16 |
| baseline | heldout | 6 | 23 | 30 (2 / 28) | 0 | 0.43 | 1.00 | 0.60 | 9 |

## Строгий учёт (только дефекты) — на 6 из 6 документов

| Система | Выборка | Док. | TP | FP (дубли / прочие) | FN | Precision | Recall | F1 | FP на ловушках |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| pipeline | heldout | 6 | 22 | 42 (0 / 42) | 1 | 0.34 | 0.96 | 0.51 | 10 |
| baseline | heldout | 6 | 23 | 30 (2 / 28) | 0 | 0.43 | 1.00 | 0.60 | 9 |

## Парный бутстреп (F1 конвейер − F1 базовый)

- heldout, lenient: -0.174, 95 % [-0.260; -0.077], документов 6
- heldout, strict: -0.100, 95 % [-0.209; +0.009], документов 6

Числа вычислены скриптом из сохранённых предсказаний; вручную не правились.
