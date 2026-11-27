import { useEffect, useState } from "react";
import { getJson } from "../api";
import { BarList, Empty, ErrorBox, ModeBadge, PageHeader, SegBar, Spinner, commitShort } from "../components";
import { Icon } from "../icons";
import { fmtDate, fmtNum, fmtPct, fmtSec } from "../labels";
import type { ApiError } from "../api";
import type { BenchRun, Benchmark as BenchData, Score, SystemScores } from "../types";

const SUMMARY_STATUS: Record<string, string> = {
  pending: "метрик нет (оценка не выполнена или не завершена)",
  partial: "метрики только по части прогонов",
  complete: "метрики вычислены",
};

type GateState = "done" | "open" | "unknown";
const GATE_LABEL: Record<GateState, string> = { done: "выполнено", open: "не выполнено", unknown: "нет данных" };
const GATE_BADGE: Record<GateState, string> = { done: "st-badge-completed", open: "st-badge-skipped", unknown: "st-badge-pending" };

/** Gates read from the saved summary only; nothing is assumed when the summary does not say. */
function gates(d: BenchData): { key: string; title: string; detail: string; state: GateState }[] {
  const yesNo = (v: boolean | null | undefined): GateState => (v === true ? "done" : v === false ? "open" : "unknown");
  const runs = d.runs ?? [];
  const live = runs.filter((r) => r.mode === "LIVE" && (r.split ?? "heldout") === "heldout");
  const liveDone = live.some((r) => r.status === "COMPLETED" && (r.documents_incomplete ?? 0) === 0);
  const scored = runs.some((r) => r.mode === "LIVE" && !!r.scores);
  const ds = d.dataset;
  return [
    { key: "frozen", title: "Протокол оценки заморожен", state: yesNo(d.protocol?.frozen),
      detail: "Правила сопоставления и метрики зафиксированы до живых прогонов и после них не меняются." },
    { key: "digest", title: "Контрольная сумма разметки совпадает", state: yesNo(d.protocol?.labels_digest_ok),
      detail: "Ручная разметка не изменялась после фиксации; приложение её не читает." },
    { key: "dataset", title: "Отложенный набор определён", state: ds ? (ds.heldout_documents ? "done" : "open") : "unknown",
      detail: ds ? "документов " + fmtNum(ds.heldout_documents) + " · размеченных дефектов во всём наборе " + fmtNum(ds.labels_total) : "сводка набора не сформирована" },
    { key: "live", title: "Живой прогон на отложенном наборе завершён", state: d.protocol ? (liveDone ? "done" : "open") : "unknown",
      detail: live.length ? "живых прогонов " + fmtNum(live.length) + "; завершённых без пропусков " + fmtNum(live.filter((r) => r.status === "COMPLETED" && (r.documents_incomplete ?? 0) === 0).length) : "живых прогонов оценки нет" },
    { key: "scored", title: "Метрики подсчитаны скриптом eval/score.py", state: d.protocol ? (scored ? "done" : "open") : "unknown",
      detail: "Строгий и мягкий учёт считаются отдельно, для конвейера и базовой линии на одной модели." },
  ];
}

function Metric({ label, value, big }: { label: string; value: string; big?: boolean }) {
  return (
    <div className={"metric" + (big ? " big" : "")}>
      <span className="num m-val">{value}</span>
      <span className="m-lbl">{label}</span>
    </div>
  );
}

function ScoreBlock({ title, caption, s, mode }: { title: string; caption: string; s: Score | undefined; mode: string }) {
  const bars = s ? ([["precision", "Precision"], ["recall", "Recall"], ["f1", "F1"]] as const)
    .filter(([k]) => typeof s[k] === "number")
    .map(([k, label]) => ({ key: k, label, display: fmtPct(s[k]), parts: [{ key: k, label, value: s[k] as number, color: mode === "strict" ? "var(--accent)" : "var(--accent-2)" }] })) : [];
  return (
    <div className={"scoreblock " + mode} data-testid={"score-" + mode}>
      <h4>{title}</h4>
      <p className="muted small">{caption}</p>
      {!s ? <p className="muted small">нет данных</p> : (
        <>
          <div className="metrics">
            <Metric big label="Precision" value={fmtPct(s.precision)} />
            <Metric big label="Recall" value={fmtPct(s.recall)} />
            <Metric big label="F1" value={fmtPct(s.f1)} />
          </div>
          {bars.length ? <BarList label={title + ": precision, recall и F1 по шкале от 0 до 1"} max={1} items={bars} /> : null}
          <div className="muted small num">TP {fmtNum(s.tp)} · FP {fmtNum(s.fp)} · FN {fmtNum(s.fn)}</div>
          <div className="muted small num">
            FP: дубликаты {fmtNum(s.fp_duplicates)} · прочие {fmtNum(s.fp_other)}
            {s.precision_without_duplicates !== undefined ? " · precision без дубликатов " + fmtPct(s.precision_without_duplicates) : ""}
          </div>
          {s.recall_by_location !== undefined ? <div className="muted small num">Диагностика: recall по местам без учёта типа {fmtPct(s.recall_by_location)}</div> : null}
          {s.documents !== undefined ? <div className="muted small num">Документов: {fmtNum(s.documents)}</div> : null}
        </>
      )}
    </div>
  );
}

function System({ title, s }: { title: string; s: SystemScores | undefined }) {
  if (!s) return <div className="card"><h3>{title}</h3><p className="muted">нет данных</p></div>;
  return (
    <div className="card">
      <h3>{title}</h3>
      <div className="grid cols-2">
        <ScoreBlock mode="lenient" title="Мягкий учёт" caption="Мягкий учёт (основная метрика протокола): дефекты и вопросы владельцу. Не является точностью подтверждённых дефектов." s={s.lenient} />
        <ScoreBlock mode="strict" title="Строгий учёт" caption="Строгий учёт: только дефекты." s={s.strict} />
      </div>
    </div>
  );
}

function RunBlock({ r }: { r: BenchRun }) {
  const total = r.documents_total ?? 0;
  const done = r.documents_completed ?? 0;
  const incomplete = r.documents_incomplete ?? 0;
  return (
    <section className="card" data-testid={"bench-run-" + r.id}>
      <h2>Прогон {r.id}{r.split ? " · набор: " + r.split : ""} <ModeBadge mode={r.mode ?? undefined} /></h2>
      <p className="disclosure small">
        <span><Icon name="cpu" size={14} />Модель: <b>{r.model ?? "не записана"}</b></span>
        <span><Icon name="layers" size={14} />Выборка: <b className="num">{fmtNum(r.documents_total)}</b> док., парный набор <b className="num">{fmtNum(r.system_pairs)}</b></span>
        <span><Icon name="dot" size={14} />Статус: <b>{r.status ?? "не записан"}</b></span>
      </p>
      {r.mode !== "LIVE" ? (
        <p className="alert warn small" data-testid="bench-not-live">
          Режим {r.mode ?? "не записан"}: это не живой вывод модели. Метрики такого прогона не характеризуют качество и в итоговую оценку не входят.
        </p>
      ) : null}
      {total > 0 ? (
        <SegBar label="Документы прогона" testId={"bench-progress-" + r.id} total={Math.max(total, done + incomplete)} parts={[
          { key: "done", label: "завершены", value: done, color: "var(--ok)" },
          { key: "inc", label: "не завершены", value: incomplete, color: "var(--warn)", hatch: true },
          { key: "rest", label: "не обработаны", value: Math.max(0, total - done - incomplete), color: "var(--sev-none)" },
        ]} />
      ) : null}
      <dl className="kv cols">
        <dt>Модель</dt><dd>{r.model ?? "—"}</dd>
        <dt>Коммит</dt><dd>{commitShort(r.git_commit)}{r.git_dirty ? " (+ незакоммиченные изменения)" : ""}</dd>
        <dt>Начало</dt><dd>{fmtDate(r.started_at)}</dd>
        <dt>Статус</dt><dd>{r.status ?? "—"}</dd>
        <dt>Документов всего</dt><dd className="num">{fmtNum(r.documents_total)}</dd>
        <dt>Завершено</dt><dd className="num">{fmtNum(r.documents_completed)}</dd>
        <dt>Не завершено</dt><dd className="num">{fmtNum(r.documents_incomplete)}</dd>
        <dt>Системы</dt><dd>{r.systems && r.systems.length ? r.systems.join(", ") : "—"}</dd>
        <dt>Парный набор (документов, завершённых всеми системами)</dt><dd className="num">{fmtNum(r.system_pairs)}</dd>
        <dt>Попыток</dt><dd className="num">{fmtNum(r.attempts)}</dd>
        <dt>Токенов</dt><dd className="num">{fmtNum(r.tokens)}</dd>
        <dt>Задержка</dt><dd className="num">{fmtSec(r.latency_s)}</dd>
      </dl>
      {r.mode !== "LIVE" ? (
        <p className="muted small" data-testid="bench-scores-hidden">
          Метрики этого прогона не показываются: в режиме {r.mode ?? "не записан"} они проверяют только проводку оценки и не описывают качество анализа.
        </p>
      ) : r.scores ? (
        <div className="grid cols-2">
          <System title="ReqSentinel (конвейер)" s={r.scores.pipeline} />
          <System title="Базовая линия (один запрос)" s={r.scores.baseline} />
        </div>
      ) : <p className="alert warn">Оценки для этого прогона не рассчитаны.</p>}
      {r.stopped ? <p className="alert warn small">Прогон остановлен: {r.stopped}</p> : null}
      {r.excluded && r.excluded.length ? (
        <ul className="plain small">{r.excluded.map((x, i) => <li key={i}>Исключён из сводки: {x.document} — {x.reasons.join("; ")}</li>)}</ul>
      ) : null}
      {r.notes && r.notes.length ? <ul className="plain small">{r.notes.map((n, i) => <li key={i}>{n}</li>)}</ul> : null}
    </section>
  );
}

interface PRF { precision?: number; recall?: number; f1?: number; tp?: number; fp?: number; fn?: number }
interface MeasuredSystem { key: string; title: string; mode: string; note?: string; strict?: PRF; lenient?: PRF }
interface Measured {
  status: string;
  message?: string;
  engine?: string;
  model?: { provider?: string; name?: string };
  defective?: {
    document?: string;
    labelled_defects?: number;
    systems?: MeasuredSystem[];
    cost?: { key: string; title: string; usd?: number; seconds?: number }[];
  };
  clean?: {
    document?: string;
    pipeline?: { defects?: number; unnecessary_questions?: number; verdict?: string };
    single?: { findings?: number };
    note?: string;
  };
  limitations?: string[];
}

const fix2 = (v: number | undefined): string => (typeof v === "number" && Number.isFinite(v) ? v.toFixed(2).replace(".", ",") : "—");

function MeasuredTable({ caption, systems, kind }: { caption: string; systems: MeasuredSystem[]; kind: "strict" | "lenient" }) {
  const counts = kind === "strict";
  return (
    <div className="table-scroll">
      <table className="mtable" data-testid={"measured-" + kind}>
        <caption>{caption}</caption>
        <thead>
          <tr>
            <th scope="col">Система</th>
            <th scope="col">Режим</th>
            <th scope="col" className="num">Precision</th>
            <th scope="col" className="num">Recall</th>
            <th scope="col" className="num">F1</th>
            {counts ? <><th scope="col" className="num">TP</th><th scope="col" className="num">FP</th><th scope="col" className="num">FN</th></> : null}
          </tr>
        </thead>
        <tbody>
          {systems.map((s) => {
            const m = s[kind];
            return (
              <tr key={s.key} data-system={s.key} data-mode={s.mode}>
                <th scope="row">{s.title}{s.note ? <span className="muted small block">{s.note}</span> : null}</th>
                <td><ModeBadge mode={s.mode} /></td>
                <td className="num">{fix2(m?.precision)}</td>
                <td className="num">{fix2(m?.recall)}</td>
                <td className="num">{fix2(m?.f1)}</td>
                {counts ? <><td className="num">{fmtNum(m?.tp)}</td><td className="num">{fmtNum(m?.fp)}</td><td className="num">{fmtNum(m?.fn)}</td></> : null}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function MeasuredResults({ m }: { m: Measured }) {
  const systems = m.defective?.systems ?? [];
  const cost = m.defective?.cost ?? [];
  return (
    <section className="card measured" data-testid="measured-results" aria-labelledby="measured-title">
      <h2 id="measured-title">Измеренные результаты сдаваемого движка {m.engine ?? ""}</h2>
      <p className="disclosure small">
        <span><Icon name="cpu" size={14} />Модель: <b>{[m.model?.provider, m.model?.name].filter(Boolean).join(" ") || "не записана"}</b></span>
        <span><Icon name="layers" size={14} />Источник чисел: <b>reports/measured-results-5r.json</b></span>
      </p>
      {m.limitations && m.limitations.length ? (
        <div className="alert warn" data-testid="measured-limitations" role="note">
          <Icon name="alert" size={16} />
          <div>
            <strong>Ограничения измерения</strong>
            <ul className="plain small">{m.limitations.map((x, i) => <li key={i}>{x}</li>)}</ul>
          </div>
        </div>
      ) : null}
      <h3>Документ с дефектами: {m.defective?.document ?? "—"} (размеченных дефектов: <span className="num">{fmtNum(m.defective?.labelled_defects)}</span>)</h3>
      {systems.length ? (
        <>
          <MeasuredTable kind="strict" systems={systems} caption="Строгий учёт: только дефекты" />
          <MeasuredTable kind="lenient" systems={systems} caption="Мягкий учёт: дефекты и вопросы владельцу" />
          <p className="muted small">
            LIVE — живой ответ модели. REPLAY — повтор записанных ответов того же прогона, а не новый живой результат; строка REPLAY показана отдельно и не заменяет строку LIVE.
          </p>
        </>
      ) : <p className="muted">нет данных</p>}
      {cost.length ? (
        <>
          <h3>Стоимость и время на документе с дефектами</h3>
          <div className="table-scroll">
            <table className="mtable" data-testid="measured-cost">
              <caption>Живые прогоны на одной модели</caption>
              <thead><tr><th scope="col">Система</th><th scope="col" className="num">Стоимость, $</th><th scope="col" className="num">Время, с</th></tr></thead>
              <tbody>
                {cost.map((c) => (
                  <tr key={c.key}><th scope="row">{c.title}</th><td className="num">{fix2(c.usd)}</td><td className="num">{fmtNum(c.seconds)}</td></tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      ) : null}
      {m.clean ? (
        <div data-testid="measured-clean">
          <h3>Документ без дефектов: {m.clean.document ?? "—"}</h3>
          <dl className="kv cols">
            <dt>Конвейер: дефектов</dt><dd className="num">{fmtNum(m.clean.pipeline?.defects)}</dd>
            <dt>Конвейер: лишних вопросов</dt><dd className="num">{fmtNum(m.clean.pipeline?.unnecessary_questions)}</dd>
            <dt>Конвейер: вердикт</dt><dd>{m.clean.pipeline?.verdict ?? "—"}</dd>
            <dt>Один запрос: замечаний</dt><dd className="num">{fmtNum(m.clean.single?.findings)}</dd>
            <dt>Recall и F1</dt><dd>не определены</dd>
          </dl>
          {m.clean.note ? <p className="muted small">{m.clean.note}</p> : null}
        </div>
      ) : null}
    </section>
  );
}

export function Benchmark() {
  const [data, setData] = useState<BenchData | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [measured, setMeasured] = useState<Measured | null>(null);
  const [measuredError, setMeasuredError] = useState<ApiError | null>(null);
  useEffect(() => {
    getJson<BenchData>("/api/benchmark").then(setData).catch(setError);
    getJson<Measured>("/api/measured-results").then(setMeasured).catch(setMeasuredError);
  }, []);

  return (
    <>
      <PageHeader title="Оценка качества" subtitle="Измеренные результаты сдаваемого движка и историческое сравнение прежнего движка" />
      {measuredError ? <ErrorBox error={measuredError} /> : null}
      {measured && measured.status === "ok" ? <MeasuredResults m={measured} /> : null}
      {measured && measured.status !== "ok" ? (
        <section className="card" data-testid="measured-missing"><h2>Измеренные результаты сдаваемого движка</h2><p className="muted">{measured.message ?? "нет данных"}</p></section>
      ) : null}
      <div className="historical-head" data-testid="historical-head" role="note">
        <h2>Историческое сравнение: прежний движок</h2>
        <p className="muted small">Всё, что ниже, относится к оценке прежней версии движка по замороженному протоколу на отложенном наборе. К сдаваемому движку эти данные не относятся.</p>
      </div>
      {error ? <ErrorBox error={error} /> : null}
      {!data && !error ? <Spinner label="Загрузка сводки…" /> : null}
      {data && data.status === "pending" ? (
        <section className="card pending" data-testid="benchmark-pending">
          <h2>Метрик пока нет</h2>
          <p>{data.message ?? "Метрик пока нет: живая оценка на отложенном наборе не выполнена."}</p>
          <h3>Что должно быть выполнено до появления чисел</h3>
          <ol className="checklist" data-testid="bench-gates">
            {gates(data).map((g, i) => (
              <li key={g.key} data-gate={g.key} data-state={g.state}>
                <span className={"ck" + (g.state === "done" ? " done" : "")} aria-hidden="true">{g.state === "done" ? <Icon name="check" size={15} /> : i + 1}</span>
                <span><strong>{g.title}</strong> <span className={"badge xs-badge " + GATE_BADGE[g.state]}>{GATE_LABEL[g.state]}</span><span className="muted small block">{g.detail}</span></span>
              </li>
            ))}
          </ol>
          {!data.protocol ? (
            <>
              <h3>Протокол оценки (общее описание; сводка ещё не сформирована скриптом eval/export_summary.py)</h3>
              <ul className="plain">
                <li>Оценка выполняется на отложенном наборе документов, зафиксированном хэшами до живых прогонов.</li>
                <li>Эталон — ручная разметка дефектов; разметка не передаётся модели и не читается приложением.</li>
                <li>Две метрики показываются рядом: мягкий учёт (основная метрика протокола) — дефекты и вопросы владельцу против размеченных дефектов и вопросов; строгий учёт — только дефекты. Мягкий учёт не является точностью подтверждённых дефектов.</li>
                <li>Конвейер сравнивается с базовой линией: один запрос к той же модели по тем же критериям.</li>
                <li>Независимый качественный аудит замечаний проводится отдельно от подсчёта метрик (eval/AUDIT.md).</li>
              </ul>
            </>
          ) : null}
          <p className="muted small">Числа появятся здесь только после живого запуска оценки и подсчёта скриптом eval/score.py.</p>
        </section>
      ) : null}
      {data && data.protocol ? (
        <>
          <section className="card">
            <h2>Протокол и набор данных</h2>
            <dl className="kv cols">
              <dt>Статус сводки</dt><dd>{SUMMARY_STATUS[data.status] ?? data.status}</dd>
              <dt>Сформирована</dt><dd>{fmtDate(data.generated_at)}</dd>
              <dt>Протокол заморожен</dt><dd>{data.protocol?.frozen === null || data.protocol?.frozen === undefined ? "—" : data.protocol.frozen ? "да" : "нет"}</dd>
              <dt>Контрольная сумма разметки</dt><dd>{data.protocol?.labels_digest_ok === null || data.protocol?.labels_digest_ok === undefined ? "—" : data.protocol.labels_digest_ok ? "совпадает" : "не совпадает"}</dd>
              <dt>Документов разработки</dt><dd className="num">{fmtNum(data.dataset?.dev_documents)}</dd>
              <dt>Документов отложенного набора</dt><dd className="num">{fmtNum(data.dataset?.heldout_documents)}</dd>
              <dt>Размеченных дефектов</dt><dd className="num">{fmtNum(data.dataset?.labels_total)}</dd>
            </dl>
            {data.dataset && (data.dataset.dev_documents || data.dataset.heldout_documents) ? (
              <>
                <h3>Состав набора, документов</h3>
                <SegBar label="Документы набора оценки" testId="bench-dataset" parts={[
                  { key: "dev", label: "разработка (для отладки, не для оценки)", value: data.dataset.dev_documents ?? 0, color: "var(--sev-info)" },
                  { key: "heldout", label: "отложенный набор (только для оценки)", value: data.dataset.heldout_documents ?? 0, color: "var(--accent-2)" },
                ]} />
              </>
            ) : null}
            {data.dataset?.labels_by_type && Object.keys(data.dataset.labels_by_type).length ? (
              <>
                <h3>Состав разметки</h3>
                <p className="small muted num">По типам: {Object.entries(data.dataset.labels_by_type).map(([k, v]) => k + " — " + fmtNum(v)).join(" · ")}</p>
              </>
            ) : null}
            {data.protocol?.description ? <p>{data.protocol.description}</p> : null}
            {data.protocol?.strict_rule ? <p className="small"><strong>Строгий учёт.</strong> {data.protocol.strict_rule}</p> : null}
            {data.protocol?.lenient_rule ? <p className="small"><strong>Мягкий учёт.</strong> {data.protocol.lenient_rule}</p> : null}
          </section>
          {(data.runs ?? []).length === 0 ? <Empty title="В сводке нет прогонов оценки" /> : (data.runs ?? []).map((r) => <RunBlock key={r.id} r={r} />)}
          <section className="card" data-testid="audit">
            <h2>Независимый качественный аудит</h2>
            <p>Статус: <strong>{data.audit?.status ?? "не указан"}</strong></p>
            {data.audit?.procedure && data.audit.procedure.length ? (
              <ol>{data.audit.procedure.map((s, i) => <li key={i}>{s}</li>)}</ol>
            ) : <p className="muted">Процедура аудита в сводке не описана.</p>}
          </section>
        </>
      ) : null}
    </>
  );
}
