"""Quality rubric.

Criterion NAMES follow the lists named by the organisers: ISO/IEC/IEEE 29148:2018 (5.2.5 — individual
requirements, 5.2.6 — set of requirements) and IEEE Std 830-1998 (4.3 — characteristics of a good SRS).
The wording below is our own operational interpretation, not a quotation of the standards, and the
tool does not certify conformance to them.
"""
from __future__ import annotations

from dataclasses import dataclass

RUBRIC_VERSION = "2026.11-r1"

ISO_IND = "ISO/IEC/IEEE 29148:2018, п. 5.2.5"
ISO_SET = "ISO/IEC/IEEE 29148:2018, п. 5.2.6"
IEEE_830 = "IEEE Std 830-1998, п. 4.3"


@dataclass(frozen=True)
class Criterion:
    id: str
    scope: str  # "requirement" | "set"
    title: str  # Russian, shown in the report
    short: str  # column header in the matrix
    sources: tuple[str, ...]
    meaning: str  # Russian operational definition for the report
    guide: str  # English review instruction for the model


INDIVIDUAL: tuple[Criterion, ...] = (
    Criterion("necessary", "requirement", "Необходимость", "Необх.", (ISO_IND,),
              "Требование описывает нужную возможность или ограничение; без него результат был бы неполным.",
              "The requirement defines a capability, characteristic or constraint that is actually needed for the stated goals; flag statements that add nothing implementable or duplicate another requirement."),
    Criterion("appropriate", "requirement", "Уместность уровня детализации", "Уместн.", (ISO_IND,),
              "Требование говорит, ЧТО нужно, и не навязывает проектных решений без необходимости.",
              "The level of abstraction fits the document; flag unnecessary implementation or design decisions (specific technologies, class names, internal mechanisms) stated as requirements without a stated reason."),
    Criterion("unambiguous", "requirement", "Однозначность", "Однозн.", (ISO_IND, IEEE_830),
              "Формулировка допускает единственное толкование: нет размытых слов, неясных ссылок и местоимений.",
              "The statement can be read in only one way; flag vague or subjective wording, undefined terms, unclear references, unclear scope of conditions, and boundaries whose inclusion is not stated — only where the surrounding text does not settle the meaning."),
    Criterion("complete", "requirement", "Полнота формулировки", "Полнота", (ISO_IND, IEEE_830),
              "В требовании есть всё, что нужно для реализации: условия, значения, единицы, поведение при ошибках и на границах.",
              "The requirement is sufficient on its own to be implemented: conditions, triggers, actors, values, units, boundary and error behaviour needed to implement it are stated or referenced; flag placeholders and unresolved references."),
    Criterion("singular", "requirement", "Единичность (атомарность)", "Атомарн.", (ISO_IND,),
              "Одно требование — одна возможность или ограничение; несколько обязательств не склеены в один пункт.",
              "The item states one capability or constraint; flag items that bundle several independent obligations that would need separate tests or could be accepted separately."),
    Criterion("feasible", "requirement", "Осуществимость", "Осущ.", (ISO_IND,),
              "Требование можно выполнить в описанных в документе условиях и ограничениях.",
              "The requirement can be realised within the constraints visible in the document; flag only what is infeasible or self-defeating on the document's own terms, not what is merely hard."),
    Criterion("verifiable", "requirement", "Проверяемость", "Проверяем.", (ISO_IND, IEEE_830),
              "Выполнение требования можно объективно проверить тестом, измерением, анализом или осмотром.",
              "Fulfilment can be proven objectively by test, measurement, analysis or inspection; flag non-measurable qualities and statements with no observable pass/fail condition."),
    Criterion("correct", "requirement", "Корректность", "Корректн.", (ISO_IND, IEEE_830),
              "Требование верно отражает описанную в документе потребность и не содержит фактических ошибок в пределах документа.",
              "The requirement accurately represents the need expressed elsewhere in the document (goals, parent items) and contains no internal factual or logical error; judge only against the document itself."),
    Criterion("conforming", "requirement", "Соответствие шаблону и правилам оформления", "Оформл.", (ISO_IND,),
              "Требование оформлено по принятым в документе правилам: есть идентификатор, единый стиль и структура.",
              "The item follows the conventions the document itself uses (identifier, structure, wording pattern); flag missing identifiers or deviations only when they hinder referencing or tracing."),
)

SET: tuple[Criterion, ...] = (
    Criterion("set_consistent", "set", "Непротиворечивость набора", "Согласов.", (ISO_SET, IEEE_830),
              "Требования, примеры, критерии приёмки и описания интерфейсов не противоречат друг другу; термины, единицы и типы данных едины.",
              "No two places of the specification conflict: business rules, acceptance criteria, data definitions, interface contracts, examples, diagrams and labels agree on behaviour, values, units, data types, names and terminology."),
    Criterion("set_complete", "set", "Полнота набора", "Полнота", (ISO_SET, IEEE_830),
              "Набор покрывает всё необходимое для реализации цели: нет пропущенных сценариев, незаполненных разделов и неописанных реакций.",
              "The set contains everything needed to build and test the described function: no missing scenarios, undefined responses to realistic situations, empty mandatory sections or TBD placeholders, undefined terms."),
    Criterion("set_feasible", "set", "Осуществимость набора", "Осущ.", (ISO_SET,),
              "Весь набор требований можно выполнить одновременно в описанных ограничениях.",
              "The complete set can be satisfied together within the stated constraints; flag combinations of requirements that cannot all hold."),
    Criterion("set_comprehensible", "set", "Понятность набора", "Понятн.", (ISO_SET,),
              "Из набора ясно, что ожидается от системы и как требования связаны между собой и с целью.",
              "The set is written so that it is clear what is expected of the system and how items relate to each other and to the stated goal."),
    Criterion("set_validatable", "set", "Возможность валидации", "Валидир.", (ISO_SET, IEEE_830),
              "Можно показать, что выполнение набора достигает цели: критерии приёмки покрывают требования и согласованы с ними.",
              "It can be shown that satisfying the set achieves the stated need: acceptance criteria exist, cover the requirements and their expected results follow from the stated rules."),
    Criterion("set_traceable", "set", "Прослеживаемость", "Прослеж.", (IEEE_830,),
              "У требований есть идентификаторы и явные связи с целью, родительскими и дочерними документами; ссылки разрешаются.",
              "Each requirement can be referenced and traced: identifiers exist, cross-references between parts and to external documents resolve, version/date of the document is identifiable."),
    Criterion("set_ranked", "set", "Ранжирование по важности и стабильности", "Приорит.", (IEEE_830,),
              "Требованиям назначены приоритеты или иная оценка важности/стабильности.",
              "Requirements carry an indication of importance, priority or stability where the document would need it for planning."),
    Criterion("set_modifiable", "set", "Модифицируемость", "Модифиц.", (IEEE_830,),
              "Структура документа позволяет менять требования без рассогласования: нет дублирования одной и той же нормы в разных местах.",
              "The structure allows changes without creating inconsistency: the same rule is not restated in several places in a way that can drift."),
)

ALL: dict[str, Criterion] = {criterion.id: criterion for criterion in (*INDIVIDUAL, *SET)}
INDIVIDUAL_IDS: tuple[str, ...] = tuple(criterion.id for criterion in INDIVIDUAL)
SET_IDS: tuple[str, ...] = tuple(criterion.id for criterion in SET)

# Generic analytical lenses for financial specifications. They are prompts for attention,
# not a list of defects that a document must contain.
FINTECH_LENSES: tuple[str, ...] = (
    "monetary amounts: currency, major vs minor units, precision, rounding, inclusive or exclusive bounds",
    "time: time zone, the event whose timestamp defines the period, period boundaries, deadlines and what they are measured from",
    "transaction lifecycle: authorisation vs posting, reversal, refund, partial amounts, late or out-of-order events",
    "repeated or duplicated events and requests: idempotency, retries, what stays unchanged",
    "authorisation and ownership of the resource being read or changed",
    "concurrent or conflicting operations on the same data",
    "interface contracts: method semantics, parameters, data types and ranges, status codes versus response bodies, error responses",
    "notifications: trigger condition, frequency limits, content, delivery guarantees",
    "auditability and data that must be stored to support the rules",
)


def title(criterion_id: str) -> str:
    criterion = ALL.get(criterion_id)
    return criterion.title if criterion else criterion_id
