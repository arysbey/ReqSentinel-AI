/* Derived views of one saved result. Every number is counted from the result itself; nothing is estimated,
   scored or smoothed. Charts and the stage view use these helpers so that all screens agree. */
import { CRITERION_LABEL, SEVERITY_LABEL, isConfirmed } from "./labels";
import type { Finding, Job, LlmCall, PassRec, RunData, RunMode, Severity, StatusInfo, Verdict } from "./types";
import type { Part } from "./components";

export const SEVERITIES: Severity[] = ["critical", "major", "minor", "info"];
export const SEV_COLOR: Record<Severity, string> = {
  critical: "var(--sev-critical)", major: "var(--sev-major)", minor: "var(--sev-minor)", info: "var(--sev-info)",
};

export const defects = (run: RunData): Finding[] => run.findings.filter((f) => f.category === "defect");

/** Defects by severity, split into confirmed (solid) and candidates (hatched). */
export function severityRows(run: RunData) {
  const found = defects(run);
  return SEVERITIES.map((s) => {
    const of = found.filter((f) => f.severity === s);
    const confirmed = of.filter((f) => isConfirmed(f.assurance)).length;
    return { severity: s, label: SEVERITY_LABEL[s], confirmed, candidates: of.length - confirmed, total: of.length };
  });
}

/** Published defects by how they were established, plus candidates the pipeline rejected. */
export function assuranceParts(run: RunData): Part[] {
  const found = defects(run);
  const n = (a: string) => found.filter((f) => f.assurance === a).length;
  return [
    { key: "established_by_rule", label: "Доказано программно", value: n("established_by_rule"), color: "var(--ok)" },
    { key: "critic_supported", label: "Подтверждено критиком", value: n("critic_supported"), color: "var(--accent-2)" },
    { key: "unverified", label: "Кандидат, не проверен", value: n("unverified"), color: "var(--warn)", hatch: true },
    { key: "rejected", label: "Отклонено проверкой", value: run.rejected_findings.length, color: "var(--sev-info)",
      note: "в отчёт не входят" },
  ];
}

export const STATUS_ORDER = ["PASS", "FAIL", "UNCERTAIN", "NOT_APPLICABLE"] as const;
export const STATUS_PART: Record<string, { label: string; color: string; hatch?: boolean }> = {
  PASS: { label: "Выполнено", color: "var(--ok)" },
  FAIL: { label: "Нарушено", color: "var(--crit)" },
  UNCERTAIN: { label: "Требует уточнения", color: "var(--warn)", hatch: true },
  NOT_APPLICABLE: { label: "Неприменимо", color: "var(--sev-none)" },
};

/** For each individual criterion: how many requirements pass, fail, stay uncertain or are not applicable. */
export function criterionRows(run: RunData) {
  const order = Object.keys(CRITERION_LABEL).filter((c) => !c.startsWith("set_"));
  const seen = new Map<string, Record<string, number>>();
  for (const review of run.reviews) {
    if (!review.reviewed) continue;
    for (const a of review.assessments) {
      const row = seen.get(a.criterion) ?? { PASS: 0, FAIL: 0, UNCERTAIN: 0, NOT_APPLICABLE: 0 };
      row[a.status] = (row[a.status] ?? 0) + 1;
      seen.set(a.criterion, row);
    }
  }
  const keys = [...order.filter((c) => seen.has(c)), ...[...seen.keys()].filter((c) => !order.includes(c))];
  return keys.map((criterion) => ({ criterion, counts: seen.get(criterion) ?? {} }));
}

export type ReqState = "confirmed" | "candidate" | "question" | "clean" | "unreviewed";
export const REQ_STATE: Record<ReqState, { label: string; color: string; hatch?: boolean }> = {
  confirmed: { label: "Есть подтверждённый дефект", color: "var(--crit)" },
  candidate: { label: "Только кандидаты в дефекты", color: "var(--warn)", hatch: true },
  question: { label: "Только вопросы и рекомендации", color: "var(--violet)" },
  clean: { label: "Без замечаний", color: "var(--ok)" },
  unreviewed: { label: "Не проверено моделью", color: "var(--sev-none)" },
};

/** Where every requirement stands after the analysis (each requirement is counted once, worst state wins). */
export function requirementStates(run: RunData): Map<string, ReqState> {
  const reviewed = new Map(run.reviews.map((r) => [r.requirement_id, r.reviewed]));
  const out = new Map<string, ReqState>();
  for (const r of run.requirements) {
    const linked = run.findings.filter((f) => f.requirement_ids.includes(r.id));
    const ds = linked.filter((f) => f.category === "defect");
    const state: ReqState = ds.some((f) => isConfirmed(f.assurance)) ? "confirmed"
      : ds.length ? "candidate" : linked.length ? "question" : reviewed.get(r.id) !== true ? "unreviewed" : "clean";
    out.set(r.id, state);
  }
  return out;
}

export function requirementParts(run: RunData): Part[] {
  const states = [...requirementStates(run).values()];
  return (Object.keys(REQ_STATE) as ReqState[]).map((k) => ({
    key: k, label: REQ_STATE[k].label, value: states.filter((s) => s === k).length, color: REQ_STATE[k].color, hatch: REQ_STATE[k].hatch,
  }));
}

/* ------------------------------------------------------------------ the eight analysis stages */

export type StageState = "pending" | "running" | "completed" | "failed" | "skipped" | "cancelled" | "incomplete";
export const STAGE_STATE_LABEL: Record<StageState, string> = {
  pending: "ожидает", running: "выполняется", completed: "выполнен", failed: "сбой", skipped: "пропущен",
  cancelled: "остановлен", incomplete: "выполнен частично",
};
export const STAGE_STATE_ICON: Record<StageState, string> = {
  pending: "pending", running: "running", completed: "done", failed: "failed", skipped: "skipped", cancelled: "cancelled",
  incomplete: "alert",
};

export interface StageView {
  key: string; title: string; hint: string; state: StageState; detail: string;
  calls?: { attempts: number; failed: number; duration: number; tokens: number | null; count: number };
}

export const STAGES: { key: string; title: string; hint: string }[] = [
  { key: "ingest", title: "Разбор документа", hint: "Блоки, строки и страницы исходного файла; модель не участвует" },
  { key: "extract", title: "Выделение требований", hint: "Модель отделяет требования от вспомогательного текста" },
  { key: "review", title: "Проверка каждого требования", hint: "9 критериев качества ISO/IEC/IEEE 29148" },
  { key: "set", title: "Анализ набора требований", hint: "Противоречия, согласованность, интерфейс, полнота и трассируемость" },
  { key: "rules", title: "Детерминированные правила", hint: "Числа, деньги, коды HTTP, идентификаторы, разделы, статусы" },
  { key: "critic", title: "Семантическая проверка", hint: "Независимый критик и арифметика проверяют кандидатов" },
  { key: "readiness", title: "Вывод о готовности", hint: "Счётчики и вердикт вычисляет код по проверенным замечаниям" },
  { key: "report", title: "Формирование отчёта", hint: "MD, HTML, JSON и PDF строятся из одного сохранённого результата" },
];

const stageOfCall = (stage: string): string =>
  stage.startsWith("extract") ? "extract" : stage.startsWith("review") ? "review" : stage.startsWith("set") ? "set"
    : stage.startsWith("critic") ? "critic" : stage;

function callStats(calls: LlmCall[]) {
  if (!calls.length) return undefined;
  const tokens = calls.map((c) => c.total_tokens);
  return {
    count: calls.length,
    attempts: calls.reduce((s, c) => s + c.attempts, 0),
    failed: calls.reduce((s, c) => s + c.failed_attempts, 0),
    duration: Math.round(calls.reduce((s, c) => s + c.duration_s, 0) * 10) / 10,
    tokens: tokens.some((t) => t === null) ? null : tokens.reduce<number>((s, t) => s + (t ?? 0), 0),
  };
}

type CallStats = ReturnType<typeof callStats>;

/** Older results have no pass records: the stage state then comes from the model call log, and says so. */
function callState(c: CallStats, failedCalls: number): StageState {
  if (!c) return "skipped";
  return failedCalls === 0 ? "completed" : failedCalls < c.count ? "incomplete" : "failed";
}

function passState(p: PassRec | undefined, cancelled: boolean): StageState {
  if (!p) return "skipped";
  if (p.status === "done" || p.status === "not_applicable") return "completed";
  if (p.status === "skipped") return cancelled ? "cancelled" : "skipped";
  if (p.status === "failed") return p.units_checked ? "incomplete" : "failed";
  return "incomplete";
}

function passDetail(p: PassRec | undefined, missing: string): string {
  if (!p) return missing;
  const units = p.units_total != null && p.unit_name ? `${p.units_checked ?? 0} из ${p.units_total} ${p.unit_name}` : "";
  const extra = p.status === "not_applicable" ? "неприменим" : "";
  return [units, extra, p.reason ?? ""].filter(Boolean).join(" · ") || p.title;
}

/** The eight stages of a saved result, from its pass records and model call log. */
export function savedStages(run: RunData): StageView[] {
  const cancelled = Boolean(run.passport.usage?.cancelled);
  const passes = run.passes ?? [];
  const by = (id: string) => passes.find((p) => p.id === id);
  const callsOf = (key: string) => run.llm_calls.filter((c) => stageOfCall(c.stage) === key);
  const calls = (key: string) => callStats(callsOf(key));
  const LOGGED = "по журналу вызовов модели (запись этапа в этой версии агента не велась)";
  const fromLog = (key: string): Omit<StageView, "key" | "title" | "hint"> => {
    const c = calls(key);
    return c ? { state: callState(c, callsOf(key).filter((x) => x.failed).length), detail: `вызовов ${c.count} · ${LOGGED}`, calls: c }
      : { state: "skipped", detail: "этап отсутствует в этой версии агента" };
  };
  const setPasses = passes.filter((p) => p.id.startsWith("set_"));
  const setStates = setPasses.map((p) => passState(p, cancelled));
  const setState: StageState = !setPasses.length ? "skipped"
    : setStates.every((s) => s === "completed") ? "completed"
      : setStates.every((s) => s === "failed") ? "failed"
        : setStates.every((s) => s === "skipped" || s === "cancelled") ? setStates[0] : "incomplete";
  const doc = run.document;
  const out: Record<string, Omit<StageView, "key" | "title" | "hint">> = {
    ingest: { state: "completed", detail: `${doc.blocks.length} блоков${doc.line_count ? " · " + doc.line_count + " строк" : ""}${doc.pages ? " · " + doc.pages + " стр." : ""}${doc.warnings.length ? " · предупреждений: " + doc.warnings.length : ""}` },
    extract: by("extract")
      ? { state: passState(by("extract"), cancelled), detail: run.requirements.length + " требований · " + passDetail(by("extract"), ""), calls: calls("extract") }
      : { ...fromLog("extract"), detail: run.requirements.length + " требований · " + fromLog("extract").detail },
    review: by("review_each") ? { state: passState(by("review_each"), cancelled), detail: passDetail(by("review_each"), ""), calls: calls("review") } : fromLog("review"),
    set: setPasses.length ? {
      state: setState, calls: calls("set"),
      detail: setPasses.map((p) => p.title.split(" (")[0] + ": " + STAGE_STATE_LABEL[passState(p, cancelled)]).join(" · "),
    } : fromLog("set"),
    rules: by("rules")
      ? { state: passState(by("rules"), cancelled), detail: `правил ${by("rules")?.units_total ?? "—"} · кандидатов ${by("rules")?.candidates ?? 0}` }
      : { state: "skipped", detail: "этап отсутствует в этой версии агента" },
    critic: by("critic") ? { state: passState(by("critic"), cancelled), detail: passDetail(by("critic"), ""), calls: calls("critic") }
      : { ...fromLog("critic"), detail: calls("critic") ? fromLog("critic").detail : "этап отсутствует в этой версии агента: замечания остались кандидатами" },
    readiness: run.readiness
      ? { state: "completed", detail: "Вердикт вычислен кодом" + (run.readiness.verdict === "INCOMPLETE_ANALYSIS" ? ": анализ не завершён, вывод о готовности не делается" : "") }
      : { state: "skipped", detail: "вердикт не сформирован" },
    report: { state: "completed", detail: "Результат сохранён; файлы отчёта строятся из него при выгрузке" },
  };
  return STAGES.map((s) => ({ ...s, ...out[s.key] }));
}

/** Job stage keys (parse, extract, review, set, critic, done) mapped onto the eight stages, from the job's own events.
 *  Events only show that the pipeline moved past a stage, not whether every unit of it succeeded; a finished job with a
 *  saved result is therefore shown through `savedStages` instead, and this view is the fallback when that is missing. */
export function jobStages(job: Job): StageView[] {
  const order = ["parse", "extract", "review", "set", "critic", "done"];
  const toStage: Record<string, string[]> = {
    parse: ["ingest"], extract: ["extract"], review: ["review"], set: ["set"], critic: ["rules", "critic"], done: ["readiness", "report"],
  };
  const at = job.stage ? order.indexOf(job.stage) : -1;
  const finished = job.status === "done";
  const stopped = job.status === "failed" || job.status === "cancelled";
  const jobKeyOf = (stageKey: string) => order.find((k) => toStage[k].includes(stageKey)) ?? "done";
  const seen = (stageKey: string) => job.events.some((e) => e.stage === jobKeyOf(stageKey));
  const state = (stageKey: string): StageState => {
    const idx = order.indexOf(jobKeyOf(stageKey));
    if (finished) return seen(stageKey) ? "completed" : "skipped";
    if (job.status === "queued" || at < 0) return "pending";
    if (idx < at) return "completed";
    if (idx === at) {
      // The pipeline runs the deterministic rules first and only then announces the critic stage (pipeline/run.py).
      if (stageKey === "rules") return "completed";
      return job.status === "failed" ? "failed" : job.status === "cancelled" ? "cancelled" : "running";
    }
    return stopped ? "skipped" : "pending";
  };
  const lastEvent = (stageKey: string) => {
    const jobKey = order.find((k) => toStage[k].includes(stageKey));
    const ev = [...job.events].reverse().find((e) => e.stage === jobKey);
    return ev?.message;
  };
  return STAGES.map((s) => ({ ...s, state: state(s.key), detail: lastEvent(s.key) ?? s.hint }));
}

export function stageParts(stages: StageView[]): Part[] {
  const colors: Record<StageState, { c: string; h?: boolean }> = {
    completed: { c: "var(--ok)" }, incomplete: { c: "var(--warn)", h: true }, failed: { c: "var(--crit)" }, skipped: { c: "var(--warn)" },
    cancelled: { c: "var(--warn)" }, running: { c: "var(--info)" }, pending: { c: "var(--sev-none)" },
  };
  return (Object.keys(colors) as StageState[]).map((k) => ({
    key: k, label: STAGE_STATE_LABEL[k], value: stages.filter((s) => s.state === k).length, color: colors[k].c, hatch: colors[k].h,
  }));
}

/* ------------------------------------------------------------------ recommended next action */

export interface NextAction { icon: string; title: string; text: string; href: string; cta: string }

/** One concrete next step, derived from the verdict and the counts; never a score. */
export function nextAction(opts: {
  run: RunData | null; mode: RunMode | undefined; verdict: Verdict | null | undefined; status: StatusInfo | null;
  confirmed: number; unverified: number; questions: number;
}): NextAction {
  const { run, mode, verdict, status, confirmed, unverified, questions } = opts;
  if (!run) {
    return { icon: "doc", title: "Загрузите документ с требованиями", text: "Markdown, текст или текстовый PDF. Разбор выполняется сразу, без обращения к модели.", href: "/studio", cta: "К загрузке" };
  }
  if (mode && mode !== "LIVE") {
    const live = status?.live.enabled;
    return {
      icon: "alert", title: `Это ${mode}, а не анализ модели`,
      text: live ? "Результат проверяет только конвейер и отчёт. Для выводов о документе запустите живой анализ." : "Результат проверяет только конвейер и отчёт. Живой анализ на этом сервере сейчас недоступен — причина указана ниже.",
      href: "/studio", cta: live ? "Запустить анализ" : "Открыть документы",
    };
  }
  if (verdict === "INCOMPLETE_ANALYSIS") {
    return { icon: "alert", title: "Анализ не завершён — вывод о готовности не делается", text: "Посмотрите, какие этапы не выполнены и почему; продолжить можно без повторных запросов (--resume).", href: "/monitor", cta: "Открыть монитор" };
  }
  const first = run.readiness?.fix_first[0];
  if (confirmed > 0 && first) {
    return { icon: "target", title: "Исправьте подтверждённые дефекты, начиная с " + first, text: "Порядок задан вердиктом: сначала критичные, затем существенные и важные вопросы.", href: "/evidence?f=" + encodeURIComponent(first), cta: "Открыть доказательства" };
  }
  if (unverified > 0) {
    return { icon: "candidate", title: `Просмотрите ${unverified} непроверенных кандидатов`, text: "Семантическая проверка их не подтвердила и не опровергла: решение за человеком.", href: first ? "/evidence?f=" + encodeURIComponent(first) : "/evidence", cta: "К доказательствам" };
  }
  if (questions > 0) {
    return { icon: "question", title: `Получите ответы владельца: ${questions}`, text: "Вопросы, которые нельзя решить по тексту документа.", href: "/decisions", cta: "Очередь решений" };
  }
  return { icon: "report", title: "Выгрузите отчёт", text: "Подтверждённых дефектов и открытых вопросов нет. Решение о старте принимает владелец документа.", href: "/reports", cta: "К отчётам" };
}
