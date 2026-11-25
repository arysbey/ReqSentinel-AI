import { useState } from "react";
import { ApiError, exportUrl } from "../api";
import { AssuranceTag, CountsBar, Empty, ErrorBox, ModeBadge, Note, RunScreen, SeverityTag, VerdictBadge, commitShort } from "../components";
import { Icon } from "../icons";
import { VERDICT_LABEL, fmtNum } from "../labels";
import { href } from "../router";
import type { RunDetail } from "../types";

const FORMATS = [
  { fmt: "md", label: "Markdown (.md)", icon: "report", text: "Основной отчёт для сдачи: вывод, замечания с цитатами и местами, паспорт прогона." },
  { fmt: "json", label: "JSON (.json)", icon: "hash", text: "Полный сохранённый результат: для повторной отрисовки, сверки и автоматической проверки." },
  { fmt: "html", label: "HTML (.html)", icon: "external", text: "Автономная страница для просмотра в браузере без сервера." },
  { fmt: "pdf", label: "PDF (.pdf)", icon: "download", text: "Печатная версия того же отчёта." },
] as const;

function Body({ d }: { d: RunDetail }) {
  const { meta, run } = d;
  const [exportError, setExportError] = useState<unknown>(null);
  const byId = new Map(run.findings.map((f) => [f.id, f]));
  const fixFirst = (run.readiness?.fix_first ?? []).map((id) => byId.get(id)).filter((f) => !!f);

  // A plain link downloads the file. If the server answers with an error JSON, a pre-flight request shows it in Russian.
  async function check(fmt: string, e: React.MouseEvent) {
    e.preventDefault();
    setExportError(null);
    const url = exportUrl(meta.id, fmt as "md");
    try {
      const res = await fetch(url);
      if (!res.ok) {
        let body: { error?: { code: string; message: string; hint?: string } } = {};
        try { body = (await res.json()) as typeof body; } catch { /* not JSON */ }
        throw new ApiError(res.status, body.error ?? { code: "HTTP_" + res.status, message: "Экспорт не удался (код " + res.status + ").", hint: null });
      }
      const blob = await res.blob();
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = "reqsentinel-" + meta.id + "." + fmt;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.setTimeout(() => URL.revokeObjectURL(a.href), 4000);
    } catch (err) {
      setExportError(err instanceof ApiError ? err : new ApiError(0, { code: "NETWORK", message: "Нет связи с локальным сервером.", hint: null }));
    }
  }

  return (
    <>
      <section className="card" aria-label="Вывод о готовности">
        <h2>Вывод о готовности</h2>
        <p className="verdict-big"><VerdictBadge verdict={meta.verdict} testId="report-verdict" /> <span className="muted small">{meta.verdict ? VERDICT_LABEL[meta.verdict] : ""}</span></p>
        {meta.recorded_verdict && meta.recorded_verdict !== meta.verdict ? (
          <p className="alert warn small">При прогоне вывод был записан как «{VERDICT_LABEL[meta.recorded_verdict] ?? meta.recorded_verdict}»; счётчики пересчитаны текущими правилами по тем же замечаниям.</p>
        ) : null}
        {run.readiness?.reasons.length ? (
          <ul className="plain" data-testid="reasons">{run.readiness.reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>
        ) : <p className="muted">Причины не записаны.</p>}
        {run.passport.incomplete_reasons.length ? (
          <>
            <h3>Причины неполноты анализа</h3>
            <ul className="plain warnline">{run.passport.incomplete_reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>
          </>
        ) : null}
      </section>

      {meta.counts ? <section aria-label="Итоги"><CountsBar counts={meta.counts} /></section> : null}
      {meta.counts ? (
        <p className="muted small num">
          Дефектов опубликовано: {fmtNum(meta.counts.defects)} (критичных {fmtNum(meta.counts.critical)}, существенных {fmtNum(meta.counts.major)}, незначительных {fmtNum(meta.counts.minor)}).
          «Подтверждено» включает только доказанное программно и подтверждённое критиком.
        </p>
      ) : null}

      <section className="card" aria-label="Что исправить в первую очередь">
        <h2>Исправить в первую очередь</h2>
        {fixFirst.length === 0 ? <p className="muted">Список пуст: в результате нет замечаний, требующих первоочередного исправления.</p> : (
          <ol className="fixfirst">
            {fixFirst.map((f) => f ? (
              <li key={f.id}>
                <a href={href("/evidence", { f: f.id })}>{f.id} · {f.title}</a> <SeverityTag value={f.severity} /> <AssuranceTag value={f.assurance} full />
              </li>
            ) : null)}
          </ol>
        )}
      </section>

      <section className="card" aria-label="Скачать отчёт" data-tour="export">
        <div className="card-head">
          <h2>Скачать отчёт</h2>
          <ModeBadge mode={run.passport.mode} />
        </div>
        <div className="format-grid">
          {FORMATS.map((f) => (
            <a key={f.fmt} className="format-card" href={exportUrl(meta.id, f.fmt)} download data-testid={"export-" + f.fmt} onClick={(e) => void check(f.fmt, e)}>
              <span className="fc-icon" aria-hidden="true"><Icon name={f.icon} size={20} /></span>
              <span className="fc-body"><strong>{f.label}</strong><span className="muted small">{f.text}</span></span>
              <Icon name="download" size={16} className="fc-go" />
            </a>
          ))}
        </div>
        {exportError ? <ErrorBox error={exportError} testId="export-error" /> : null}
        <p className="muted small">Все форматы строятся из одного результата прогона. Сохранённый прогон не пересчитывается заново: отчёт заново отрисовывается из записанных данных.</p>
        {run.passport.mode !== "LIVE" ? <Note tone="warn">Режим {run.passport.mode}: это не анализ модели, и в каждом файле это указано в паспорте.</Note> : null}
        <dl className="kv cols small">
          <dt>Коммит движка</dt><dd className="mono">{commitShort(run.passport.git_commit)}</dd>
          <dt>Отпечаток движка</dt><dd className={run.passport.engine_fingerprint ? "mono wrap" : "muted"}>{run.passport.engine_fingerprint ?? "не записан (прогон сделан до этапа 3Б)"}</dd>
          <dt>SHA-256 документа</dt><dd className="mono wrap">{run.passport.document_sha256}</dd>
        </dl>
        <p className="small" data-testid="provenance-note">{meta.provenance ?? "Происхождение не указано."}</p>
      </section>
    </>
  );
}

export function Reports() {
  return (
    <RunScreen title="Отчёты" subtitle="Вывод, причины и выгрузка отчёта" provenance>
      {(d) => (d.run ? <Body d={d} /> : <Empty title="Нет данных" />)}
    </RunScreen>
  );
}
