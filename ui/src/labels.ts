import type { Assurance, Category, Severity, Verdict } from "./types";

export const VERDICT_LABEL: Record<string, string> = {
  READY: "Готов",
  READY_WITH_CONDITIONS: "Готов с условиями",
  NOT_READY: "Не готов",
  INCOMPLETE_ANALYSIS: "Анализ не завершён",
};
export const verdictTone = (v: Verdict | string | null | undefined): string =>
  v === "READY" ? "ok" : v === "READY_WITH_CONDITIONS" ? "warn" : v === "NOT_READY" ? "crit" : "muted";

export const ASSURANCE_LABEL: Record<Assurance, string> = {
  established_by_rule: "Доказано программно",
  critic_supported: "Подтверждено критиком",
  unverified: "Не проверено — кандидат",
  rejected: "Отклонено",
};
export const isConfirmed = (a: Assurance): boolean => a === "established_by_rule" || a === "critic_supported";

export const CATEGORY_LABEL: Record<Category, string> = {
  defect: "Дефект",
  question: "Вопрос владельцу",
  recommendation: "Рекомендация",
};

export const SEVERITY_LABEL: Record<Severity, string> = {
  critical: "Критичный",
  major: "Существенный",
  minor: "Незначительный",
  info: "Информация",
};
export const SEVERITY_RANK: Record<string, number> = { critical: 0, major: 1, minor: 2, info: 3 };

export const KIND_LABEL: Record<string, string> = {
  business_goal: "Бизнес-цель",
  functional: "Функциональное",
  non_functional: "Нефункциональное",
  data: "Данные",
  integration: "Интеграция",
  interface: "Интерфейс",
  ui: "Экран",
  constraint: "Ограничение",
  acceptance_criterion: "Критерий приёмки",
};

export const FINDING_TYPE_LABEL: Record<string, string> = {
  ambiguity: "Неоднозначность",
  unverifiable: "Непроверяемость",
  incomplete: "Неполнота",
  contradiction: "Противоречие",
  inconsistency: "Несогласованность",
  omission: "Пропуск",
  not_singular: "Несколько требований в одном",
  design_constraint: "Ограничение решения",
  infeasible: "Невыполнимость",
  incorrect: "Некорректность",
  unnecessary: "Лишнее требование",
  traceability_gap: "Нет трассируемости",
  terminology: "Терминология",
  redundancy: "Дублирование",
  nonconforming: "Несоответствие формату",
  other: "Другое",
};

export const CRITERION_LABEL: Record<string, string> = {
  necessary: "Необходимость",
  appropriate: "Уместность",
  unambiguous: "Однозначность",
  complete: "Полнота",
  singular: "Единственность",
  feasible: "Выполнимость",
  verifiable: "Проверяемость",
  correct: "Корректность",
  conforming: "Соответствие формату",
  set_complete: "Набор: полнота",
  set_comprehensible: "Набор: понятность",
  set_consistent: "Набор: непротиворечивость",
  set_feasible: "Набор: выполнимость",
  set_modifiable: "Набор: изменяемость",
  set_ranked: "Набор: приоритизация",
  set_traceable: "Набор: трассируемость",
  set_validatable: "Набор: валидируемость",
};
export const criterionLabel = (c: string): string => CRITERION_LABEL[c] ?? c;

export const STATUS_SYMBOL: Record<string, { sym: string; label: string; tone: string }> = {
  PASS: { sym: "✓", label: "PASS — выполнено", tone: "ok" },
  FAIL: { sym: "✗", label: "FAIL — нарушено", tone: "crit" },
  UNCERTAIN: { sym: "?", label: "UNCERTAIN — не определено", tone: "warn" },
  NOT_APPLICABLE: { sym: "—", label: "N/A — неприменимо", tone: "muted" },
};

export const MODE_NOTE: Record<string, string> = {
  LIVE: "Живой прогон: ответы модели Gemini.",
  MOCK: "MOCK: модель не вызывалась. Это не результат анализа и не живой вывод LLM.",
  REPLAY: "REPLAY: воспроизведение записанных ответов. Это не живой вывод LLM.",
};

export const PASS_STATUS_LABEL: Record<string, string> = {
  done: "выполнен",
  not_applicable: "неприменим",
  failed: "сбой",
  skipped: "пропущен",
};

export const JOB_STATUS_LABEL: Record<string, string> = {
  queued: "в очереди",
  running: "выполняется",
  done: "завершено",
  failed: "ошибка",
  cancelled: "остановлено",
};

export function fmtDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  return iso.replace("T", " ").slice(0, 16);
}
export function fmtNum(n: number | null | undefined): string {
  return n === null || n === undefined ? "—" : n.toLocaleString("ru-RU");
}
export function fmtSec(n: number | null | undefined): string {
  return n === null || n === undefined ? "—" : n.toLocaleString("ru-RU", { maximumFractionDigits: 1 }) + " с";
}
export function fmtBytes(n: number): string {
  if (n < 1024) return n + " Б";
  if (n < 1048576) return (n / 1024).toLocaleString("ru-RU", { maximumFractionDigits: 1 }) + " КБ";
  return (n / 1048576).toLocaleString("ru-RU", { maximumFractionDigits: 1 }) + " МБ";
}
export function fmtPct(n: number | null | undefined): string {
  return n === null || n === undefined ? "—" : (n * 100).toLocaleString("ru-RU", { maximumFractionDigits: 1 }) + " %";
}
