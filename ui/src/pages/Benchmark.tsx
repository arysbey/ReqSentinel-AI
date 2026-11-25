import { useEffect, useState } from "react";
import { getJson } from "../api";
import { Empty, ErrorBox, ModeBadge, PageHeader, Spinner, commitShort } from "../components";
import { fmtDate, fmtNum, fmtPct, fmtSec } from "../labels";
import type { ApiError } from "../api";
import type { BenchRun, Benchmark as BenchData, Score, SystemScores } from "../types";

const SUMMARY_STATUS: Record<string, string> = {
  pending: "метрик нет (оценка не выполнена или не завершена)",
  partial: "метрики только по части прогонов",
  complete: "метрики вычислены",
};

function Metric({ label, value, big }: { label: string; value: string; big?: boolean }) {
  return (
    <div className={"metric" + (big ? " big" : "")}>
      <span className="num m-val">{value}</span>
      <span className="m-lbl">{label}</span>
    </div>
  );
}

function ScoreBlock({ title, caption, s, mode }: { title: string; caption: string; s: Score | undefined; mode: string }) {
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
  return (
    <section className="card" data-testid={"bench-run-" + r.id}>
      <h2>Прогон {r.id}{r.split ? " · набор: " + r.split : ""} <ModeBadge mode={r.mode ?? undefined} /></h2>
      {r.mode !== "LIVE" ? (
        <p className="alert warn small" data-testid="bench-not-live">
          Режим {r.mode ?? "не записан"}: это не живой вывод модели. Метрики такого прогона не характеризуют качество и в итоговую оценку не входят.
        </p>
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
      {r.scores ? (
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

export function Benchmark() {
  const [data, setData] = useState<BenchData | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  useEffect(() => {
    getJson<BenchData>("/api/benchmark").then(setData).catch(setError);
  }, []);

  return (
    <>
      <PageHeader title="Оценка качества" subtitle="Сопоставление замечаний с независимой ручной разметкой на отложенном наборе" />
      {error ? <ErrorBox error={error} /> : null}
      {!data && !error ? <Spinner label="Загрузка сводки…" /> : null}
      {data && data.status === "pending" ? (
        <section className="card pending" data-testid="benchmark-pending">
          <h2>Метрик пока нет</h2>
          <p>{data.message ?? "Метрик пока нет: живая оценка на отложенном наборе не выполнена."}</p>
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
            {data.dataset?.labels_by_type && Object.keys(data.dataset.labels_by_type).length ? (
              <p className="small muted num">По типам: {Object.entries(data.dataset.labels_by_type).map(([k, v]) => k + " — " + fmtNum(v)).join(" · ")}</p>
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
