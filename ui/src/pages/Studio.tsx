import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, del, getJson, postEmpty, postForm } from "../api";
import { jobStages, savedStages } from "../analytics";
import { ErrorBox, ModeBadge, PageHeader, VerdictBadge } from "../components";
import { Icon } from "../icons";
import { JOB_STATUS_LABEL, fmtBytes, fmtNum } from "../labels";
import { StagePipeline } from "../pipeline";
import { href } from "../router";
import { useWorkspace } from "../store";
import type { Job, RunData, RunDetail, UploadInfo } from "../types";

const FINAL = ["done", "failed", "cancelled"];

/** A finished job's saved result: its pass records say which stages ran fully, partly or not at all. */
function useSavedResult(entryId: string | null): RunData | null {
  const [saved, setSaved] = useState<{ id: string; run: RunData } | null>(null);
  useEffect(() => {
    if (!entryId) return;
    let alive = true;
    getJson<RunDetail>("/api/runs/" + encodeURIComponent(entryId))
      .then((d) => alive && setSaved({ id: entryId, run: d.run }))
      .catch(() => alive && setSaved(null));
    return () => {
      alive = false;
    };
  }, [entryId]);
  return saved && saved.id === entryId ? saved.run : null;
}

export function JobPanel({ job, onCancel, cancelling }: { job: Job; onCancel?: () => void; cancelling?: boolean }) {
  const finished = FINAL.includes(job.status);
  const resultId = finished && job.entry_id ? job.entry_id : null;
  const saved = useSavedResult(resultId);
  const stages = saved ? savedStages(saved) : jobStages(job);
  const last = job.events.length ? job.events[job.events.length - 1].t : 0;
  return (
    <div className="job" data-testid="job-panel">
      <div className="job-head">
        <span className={"badge job-" + job.status} data-testid="job-status" data-status={job.status}>
          {JOB_STATUS_LABEL[job.status] ?? job.status}
        </span>
        <span className="muted small">{job.document_name} · режим {job.mode === "live" ? "LIVE" : "MOCK"}{last ? " · прошло " + last.toLocaleString("ru-RU", { maximumFractionDigits: 1 }) + " с" : ""}</span>
        {job.cancel_requested && !finished ? <span className="badge warn">остановка запрошена</span> : null}
        {!finished && onCancel ? (
          <button type="button" className="btn danger" data-testid="cancel-job" onClick={onCancel} disabled={cancelling || job.cancel_requested}>
            <Icon name="square" size={15} />Остановить
          </button>
        ) : null}
      </div>
      <p className="telemetry-note" data-testid="job-stages-note">
        <Icon name="pulse" size={15} />
        {saved ? <>Итог задания по сохранённому результату <strong>{resultId}</strong>: состояния этапов взяты из записей этапов и журнала вызовов модели.</>
          : finished ? "Итог по событиям задания: сохранённый результат недоступен, поэтому частичное выполнение этапа здесь не видно."
            : "Живое наблюдение: состояния этапов берутся из событий этого задания на сервере."}
      </p>
      <StagePipeline stages={stages} source={saved ? "saved" : "live"} testId="job-stages" />
      {job.error ? <ErrorBox error={new ApiError(0, job.error)} testId="job-error" /> : null}
      {job.events.length === 0 ? (
        <p className="muted small">Сообщений конвейера пока нет.</p>
      ) : (
        <details className="table-toggle" open={!finished}>
          <summary>Журнал конвейера · сообщений {fmtNum(job.events.length)}</summary>
          <ul className="events" aria-label="Журнал конвейера">
            {job.events.map((e, i) => (
              <li key={i}>
                <span className="t num">{e.t.toLocaleString("ru-RU", { minimumFractionDigits: 1 })} с</span> {e.message}
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

export function Studio() {
  const { status, setCurrentId, refresh } = useWorkspace();
  const [upload, setUpload] = useState<UploadInfo | null>(null);
  const [uploadError, setUploadError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const [drag, setDrag] = useState(false);
  const [mode, setMode] = useState<"dry_run" | "live">("dry_run");
  const [confirmLive, setConfirmLive] = useState(false);
  const [noConf, setNoConf] = useState(false);
  const [startError, setStartError] = useState<unknown>(null);
  const [job, setJob] = useState<Job | null>(null);
  const [cancelling, setCancelling] = useState(false);
  const input = useRef<HTMLInputElement>(null);

  // Resume showing a job that is already running on the server.
  useEffect(() => {
    if (status?.active_job && !job) setJob(status.active_job);
  }, [status, job]);

  const jobId = job?.id;
  const jobStatus = job?.status;
  useEffect(() => {
    if (!jobId || (jobStatus && FINAL.includes(jobStatus))) return;
    let alive = true;
    const timer = window.setInterval(() => {
      getJson<Job>("/api/jobs/" + encodeURIComponent(jobId))
        .then((j) => {
          if (!alive) return;
          setJob(j);
          if (FINAL.includes(j.status)) {
            window.clearInterval(timer);
            refresh();
          }
        })
        .catch(() => undefined);
    }, 700);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
  }, [jobId, jobStatus, refresh]);

  const send = useCallback(async (file: File | undefined) => {
    if (!file) return;
    setBusy(true);
    setUploadError(null);
    setUpload(null);
    setStartError(null);
    try {
      const form = new FormData();
      form.append("file", file);
      setUpload(await postForm<UploadInfo>("/api/uploads", form));
    } catch (e) {
      setUploadError(e);
    } finally {
      setBusy(false);
      if (input.current) input.current.value = "";
    }
  }, []);

  const liveMode = status?.modes.find((m) => m.id === "live");
  const dryMode = status?.modes.find((m) => m.id === "dry_run");
  const liveOk = !!liveMode?.available;
  const running = !!job && !FINAL.includes(job.status);
  const canStart = !!upload && !running && !busy && (mode === "dry_run" || (liveOk && confirmLive && noConf));

  async function start() {
    if (!upload) return;
    setStartError(null);
    try {
      const form = new FormData();
      form.append("upload_id", upload.upload_id);
      form.append("mode", mode);
      form.append("confirm_live", mode === "live" && confirmLive ? "true" : "false");
      form.append("no_confidential_data", mode === "live" && noConf ? "true" : "false");
      setJob(await postForm<Job>("/api/analyses", form));
    } catch (e) {
      setStartError(e);
    }
  }

  async function cancel() {
    if (!job) return;
    setCancelling(true);
    try {
      setJob(await postEmpty<Job>("/api/jobs/" + encodeURIComponent(job.id) + "/cancel"));
    } catch (e) {
      setStartError(e);
    } finally {
      setCancelling(false);
    }
  }

  async function discard() {
    if (!upload) return;
    try {
      await del("/api/uploads/" + encodeURIComponent(upload.upload_id));
    } catch (e) {
      setStartError(e);
    }
    setUpload(null);
  }

  return (
    <>
      <PageHeader title="Документы" subtitle="Загрузка документа с требованиями, запуск и ход анализа" />
      <ol className="steps-line" aria-label="Порядок работы">
        <li className={upload ? "done" : "cur"}><span className="n">{upload ? <Icon name="check" size={14} /> : "1"}</span>Загрузка и разбор</li>
        <li className={job ? "done" : upload ? "cur" : ""}><span className="n">{job ? <Icon name="check" size={14} /> : "2"}</span>Режим и запуск</li>
        <li className={job?.status === "done" ? "done" : job ? "cur" : ""}><span className="n">{job?.status === "done" ? <Icon name="check" size={14} /> : "3"}</span>Ход анализа и результат</li>
      </ol>
      <section className="card" aria-label="Загрузка" data-tour="upload">
        <h2>1. Загрузка</h2>
        <div
          className={"dropzone" + (drag ? " drag" : "")}
          onDragOver={(e) => { e.preventDefault(); setDrag(true); }}
          onDragLeave={() => setDrag(false)}
          onDrop={(e) => { e.preventDefault(); setDrag(false); void send(e.dataTransfer.files[0]); }}
        >
          <span className="dz-icon" aria-hidden="true"><Icon name="doc" size={24} /></span>
          <p><strong>Перетащите файл сюда</strong> или выберите на диске.</p>
          <p className="muted small">
            Форматы: .md, .markdown, .txt, текстовый .pdf. Текст — до 2 МБ, PDF — до {status ? fmtBytes(status.limits.max_upload_bytes) : "25 МБ"}.
            Файл разбирается локально; модель вызывается только после явного запуска живого режима.
          </p>
          <label className="btn">
            Выбрать файл
            <input
              ref={input}
              type="file"
              accept=".md,.markdown,.txt,.pdf"
              data-testid="upload-input"
              className="file-input"
              onChange={(e) => void send(e.target.files?.[0])}
            />
          </label>
          {busy ? <p role="status">Проверка файла…</p> : null}
        </div>
        {uploadError ? <ErrorBox error={uploadError} testId="upload-error" /> : null}
        {upload ? (
          <div className="upload-result" data-testid="upload-result">
            <h3>Файл принят и разобран</h3>
            <dl className="kv">
              <dt>Имя</dt><dd>{upload.name}</dd>
              <dt>Формат</dt><dd>{upload.format}</dd>
              <dt>Размер</dt><dd className="num">{fmtBytes(upload.size_bytes)}</dd>
              <dt>Блоков</dt><dd className="num">{fmtNum(upload.blocks)}</dd>
              <dt>Разделов</dt><dd className="num">{fmtNum(upload.sections)}</dd>
              <dt>Строк</dt><dd className="num">{fmtNum(upload.lines)}</dd>
              <dt>Страниц</dt><dd className="num">{fmtNum(upload.pages)}</dd>
              <dt>Текст извлечён полностью</dt><dd>{upload.extraction_complete ? "да" : "нет"}</dd>
              <dt>SHA-256</dt><dd className="mono wrap">{upload.sha256}</dd>
              <dt>Оценка числа запросов (LIVE)</dt>
              <dd className="num">{fmtNum(upload.estimate.requests_low)}–{fmtNum(upload.estimate.requests_high)} из лимита {fmtNum(upload.estimate.max_requests)}</dd>
            </dl>
            <p className="muted small">{upload.estimate.note}</p>
            {upload.warnings.length ? (
              <ul className="plain warnline" aria-label="Предупреждения разбора">
                {upload.warnings.map((w, i) => <li key={i}>{w}</li>)}
              </ul>
            ) : null}
            <button type="button" className="btn ghost" onClick={() => void discard()}>Удалить загруженный файл</button>
          </div>
        ) : null}
      </section>

      <section className="card" aria-label="Режим и запуск">
        <h2>2. Режим и запуск</h2>
        {!status ? <p className="muted">Состояние сервера загружается…</p> : null}
        <fieldset className="modes">
          <legend className="sr">Режим анализа</legend>
          {dryMode ? (
            <label className={"mode-opt" + (mode === "dry_run" ? " sel" : "")}>
              <input type="radio" name="mode" value="dry_run" checked={mode === "dry_run"} onChange={() => setMode("dry_run")} data-testid="mode-dry_run" />
              <span>
                <strong>Структурный прогон без LLM (MOCK)</strong> <ModeBadge mode="MOCK" />
                <span className="muted block">{dryMode.reason} Это не анализ качества требований.</span>
              </span>
            </label>
          ) : null}
          {liveMode ? (
            <label className={"mode-opt" + (mode === "live" ? " sel" : "") + (liveOk ? "" : " disabled")}>
              <input type="radio" name="mode" value="live" checked={mode === "live"} disabled={!liveOk} onChange={() => setMode("live")} data-testid="mode-live" />
              <span>
                <strong>{liveMode.title}</strong> <ModeBadge mode="LIVE" />
                {!liveOk ? <span className="muted block" data-testid="live-disabled-reason">Недоступно. {liveMode.reason}</span> : null}
              </span>
            </label>
          ) : null}
        </fieldset>
        {mode === "live" && liveOk ? (
          <div className="confirm">
            <label className="check">
              <input type="checkbox" checked={confirmLive} onChange={(e) => setConfirmLive(e.target.checked)} data-testid="confirm-live" />
              <span>Я понимаю, что живой анализ расходует бесплатную квоту Gemini.</span>
            </label>
            <label className="check">
              <input type="checkbox" checked={noConf} onChange={(e) => setNoConf(e.target.checked)} data-testid="confirm-data" />
              <span>В документе нет конфиденциальных банковских данных.</span>
            </label>
            {status ? <p className="muted small">{status.data_notice}</p> : null}
          </div>
        ) : null}
        <div className="actions">
          <button type="button" className="btn primary" data-testid="start-analysis" disabled={!canStart} onClick={() => void start()}>
            {mode === "live" ? "Запустить живой анализ" : "Запустить структурный прогон (MOCK)"}
          </button>
          {!upload ? <span className="muted small">Сначала загрузите файл.</span> : null}
          {running ? <span className="muted small">Одновременно выполняется только одно задание.</span> : null}
        </div>
        {startError ? <ErrorBox error={startError} testId="start-error" /> : null}
      </section>

      {job ? (
        <section className="card" aria-label="Ход анализа">
          <h2>3. Ход анализа</h2>
          <JobPanel job={job} onCancel={() => void cancel()} cancelling={cancelling} />
          {job.status === "done" && job.entry_id ? (
            <div className="job-done" data-testid="job-result">
              <p>
                Результат сохранён: <strong>{job.entry_id}</strong> <VerdictBadge verdict={job.verdict} />
                {job.mode !== "live" ? <> <ModeBadge mode="MOCK" /> <span className="muted">не живой анализ</span></> : null}
              </p>
              <div className="actions">
                <a className="btn primary" data-testid="open-result" href={href("/reports")} onClick={() => setCurrentId(job.entry_id as string)}>Открыть отчёт</a>
                <a className="btn" href={href("/requirements")} onClick={() => setCurrentId(job.entry_id as string)}>Требования</a>
              </div>
            </div>
          ) : null}
        </section>
      ) : null}
    </>
  );
}
