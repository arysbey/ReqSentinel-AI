import { useEffect, useState } from "react";
import { getJson } from "../api";
import { STAGES, savedStages, stageParts } from "../analytics";
import { BarList, Empty, RunScreen, SegBar, commitShort } from "../components";
import { Icon } from "../icons";
import { PASS_STATUS_LABEL, fmtDate, fmtNum, fmtSec } from "../labels";
import { StagePipeline } from "../pipeline";
import type { Job, RunData } from "../types";
import { JobPanel } from "./Studio";

const FINAL = ["done", "failed", "cancelled"];

function Jobs() {
  const [jobs, setJobs] = useState<Job[] | null>(null);
  useEffect(() => {
    let alive = true;
    let timer = 0;
    const load = () =>
      getJson<{ jobs: Job[] }>("/api/jobs")
        .then((r) => {
          if (!alive) return;
          setJobs(r.jobs);
          timer = window.setTimeout(load, r.jobs.some((j) => !FINAL.includes(j.status)) ? 1000 : 5000);
        })
        .catch(() => {
          if (alive) timer = window.setTimeout(load, 5000);
        });
    void load();
    return () => {
      alive = false;
      window.clearTimeout(timer);
    };
  }, []);
  return (
    <section className="card" aria-label="Задания">
      <div className="card-head"><h2>Задания рабочего пространства</h2><span className="muted small">состояние берётся из событий задания на сервере</span></div>
      {jobs === null ? <p className="muted">Загрузка…</p> : jobs.length === 0 ? (
        <p className="muted" data-testid="no-jobs">С момента запуска сервера заданий не было.</p>
      ) : jobs.map((j) => (
        <details key={j.id} open={!FINAL.includes(j.status)} className="job-item">
          <summary>{fmtDate(j.created_at)} · {j.document_name} · {j.status}</summary>
          <JobPanel job={j} />
        </details>
      ))}
    </section>
  );
}

function Detail({ run, runId }: { run: RunData; runId: string }) {
  const p = run.passport;
  const u = p.usage;
  const stages = savedStages(run);
  const timed = stages.filter((s) => s.calls);
  const successful = u ? u.fresh_attempts - u.fresh_failed_attempts : 0;
  return (
    <>
      <section className="card" aria-label="Этапы анализа">
        <div className="card-head">
          <h2>Этапы анализа</h2>
          <span className="badge muted" data-testid="playback-label"><Icon name="clock" size={13} />Историческая запись прогона {runId}</span>
        </div>
        <p className="telemetry-note"><Icon name="info" size={15} />Состояния восстановлены из сохранённого результата (записи этапов и журнал вызовов модели), а не наблюдаются вживую. Ход текущего задания — ниже, в разделе «Задания».</p>
        <div className="monitor-grid">
          <StagePipeline stages={stages} source="saved" testId="stage-pipeline" />
          <div className="monitor-side">
            <h3>Этапы по состоянию</h3>
            <SegBar label="Этапы по состоянию" parts={stageParts(stages)} />
            <h3>Время модели по этапам</h3>
            {timed.length ? (
              <BarList label="Время обращений к модели по этапам, секунды" items={timed.map((s) => ({
                key: s.key, label: s.title, display: fmtSec(s.calls?.duration),
                parts: [{ key: "t", label: "секунд", value: s.calls?.duration ?? 0, color: "var(--accent-2)" }],
              }))} />
            ) : <p className="muted small">Обращений к модели в этом прогоне нет (MOCK или REPLAY без журнала времени).</p>}
            <h3>Токены по этапам</h3>
            {timed.some((s) => s.calls?.tokens) ? (
              <BarList label="Токены по этапам" items={timed.map((s) => ({
                key: s.key, label: s.title, display: s.calls?.tokens === null ? "—" : fmtNum(s.calls?.tokens),
                parts: [{ key: "k", label: "токенов", value: s.calls?.tokens ?? 0, color: "var(--violet)" }],
              }))} />
            ) : <p className="muted small">Счётчики токенов не записаны.</p>}
            <h3>Попытки против жёсткого лимита</h3>
            {u && u.fresh_attempts > 0 ? (
              <SegBar label="Свежие попытки обращения к модели и остаток лимита" total={Math.max(u.max_requests, u.fresh_attempts)} parts={[
                { key: "ok", label: "успешные попытки", value: successful, color: "var(--ok)" },
                { key: "fail", label: "неудачные попытки", value: u.fresh_failed_attempts, color: "var(--crit)" },
                { key: "left", label: "остаток лимита", value: Math.max(0, u.max_requests - u.fresh_attempts), color: "var(--sev-none)" },
              ]} />
            ) : <p className="muted small">Свежих попыток нет: {p.mode === "LIVE" ? "расход не записан" : "режим " + p.mode + " не обращается к модели"}.</p>}
          </div>
        </div>
      </section>

      <section className="card" aria-label="Паспорт прогона">
        <h2>Паспорт прогона</h2>
        <dl className="kv cols" data-testid="passport">
          <dt>Режим</dt><dd>{p.mode}</dd>
          <dt>Провайдер</dt><dd>{p.provider}</dd>
          <dt>Модель</dt><dd>{p.model}</dd>
          <dt>Версии модели</dt><dd>{p.model_versions.length ? p.model_versions.join(", ") : "—"}</dd>
          <dt>Версия агента</dt><dd>{p.agent_version}</dd>
          <dt>Коммит</dt><dd>{commitShort(p.git_commit)}{p.git_dirty ? " · есть незакоммиченные изменения" : p.git_dirty === false ? " · чисто" : ""}</dd>
          <dt>Отпечаток движка</dt><dd className={p.engine_fingerprint ? "mono wrap" : "muted"} data-testid="engine-fingerprint">{p.engine_fingerprint ?? "не записан (прогон сделан до этапа 3Б)"}</dd>
          <dt>Версия рубрики</dt><dd>{p.rubric_version}</dd>
          <dt>Начало</dt><dd>{fmtDate(p.started_at)}</dd>
          <dt>Окончание</dt><dd>{fmtDate(p.finished_at)}</dd>
          <dt>Длительность</dt><dd className="num">{fmtSec(p.duration_s)}</dd>
          <dt>Статус</dt><dd>{p.status}</dd>
          <dt>Документ</dt><dd>{p.document_name} ({p.document_format})</dd>
          <dt>SHA-256</dt><dd className="mono wrap">{p.document_sha256}</dd>
        </dl>
        {p.incomplete_reasons.length ? (
          <>
            <h3>Причины неполноты</h3>
            <ul className="plain warnline" data-testid="incomplete-reasons">{p.incomplete_reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>
          </>
        ) : <p className="muted small">Причин неполноты не записано.</p>}
      </section>

      <section className="card" aria-label="Расход">
        <h2>Расход и лимиты</h2>
        {!u ? <p className="muted">Для этого прогона расход не записан.</p> : (
          <dl className="kv cols" data-testid="usage">
            <dt>Попытки (жёсткий лимит)</dt><dd className="num">{fmtNum(u.fresh_attempts)} из {fmtNum(u.max_requests)}</dd>
            <dt>Неудачных попыток</dt><dd className="num">{fmtNum(u.fresh_failed_attempts)}</dd>
            <dt>Успешных вызовов</dt><dd className="num">{fmtNum(u.fresh_successful_calls)}</dd>
            <dt>Токены (мягкий лимит)</dt><dd className="num">{fmtNum(u.fresh_total_tokens)} из {fmtNum(u.max_total_tokens)}{u.fresh_usage_complete ? "" : " · данные неполные"}</dd>
            <dt>Резерв на ответ, токенов</dt><dd className="num">{fmtNum(u.output_allowance)}</dd>
            <dt>Превышение мягкого лимита</dt><dd className="num">{fmtNum(u.token_overrun)}</dd>
            <dt>Остановлен пользователем</dt><dd>{u.cancelled ?? "нет"}</dd>
            <dt>Бюджет исчерпан</dt><dd>{u.budget_exhausted ? "да" : "нет"}</dd>
            <dt>Воспроизведённых / имитированных вызовов</dt><dd className="num">{fmtNum(u.replayed_calls)} / {fmtNum(u.mock_calls)}</dd>
          </dl>
        )}
        {u && u.fallback_events.length ? (
          <><h3>События переключения моделей</h3><ul className="plain small">{u.fallback_events.map((x, i) => <li key={i}>{x}</li>)}</ul></>
        ) : null}
      </section>

      <section className="card" aria-label="Покрытие проходов">
        <h2>Покрытие проходов</h2>
        {(run.passes ?? []).length === 0 ? <p className="muted" data-testid="no-passes">В этом прогоне нет записи о проходах (результат сохранён более ранней версией); этапы выше восстановлены по журналу вызовов.</p> : (
          <div className="table-wrap">
            <table className="data" data-testid="passes">
              <thead><tr><th scope="col">Проход</th><th scope="col">Метод</th><th scope="col">Статус</th><th scope="col">Проверено</th><th scope="col">Кандидатов</th><th scope="col">Причина и заметки</th></tr></thead>
              <tbody>
                {run.passes.map((x) => (
                  <tr key={x.id}>
                    <td><strong>{x.title}</strong><div className="muted small">{x.id}</div></td>
                    <td>{x.method}</td>
                    <td><span className={"badge ps-" + x.status}>{PASS_STATUS_LABEL[x.status] ?? x.status}</span></td>
                    <td className="num">{x.units_checked === null ? "—" : fmtNum(x.units_checked)} из {x.units_total === null ? "—" : fmtNum(x.units_total)} {x.unit_name ?? ""}</td>
                    <td className="num">{fmtNum(x.candidates)}</td>
                    <td className="small">{x.reason ?? ""}{x.notes.map((n, i) => <div key={i} className="muted">{n}</div>)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="card" aria-label="Обращения к модели">
        <h2>Обращения к модели</h2>
        {run.llm_calls.length === 0 ? <p className="muted" data-testid="no-calls">Обращений к модели в этом прогоне нет.</p> : (
          <div className="table-wrap">
            <table className="data" data-testid="llm-calls">
              <thead>
                <tr><th scope="col">Этап</th><th scope="col">Модель</th><th scope="col">Источник</th><th scope="col">Попыток / сбоев</th><th scope="col">Время</th><th scope="col">Токены: запрос</th><th scope="col">ответ</th><th scope="col">рассуждение</th><th scope="col">всего</th></tr>
              </thead>
              <tbody>
                {run.llm_calls.map((c, i) => (
                  <tr key={i} className={c.failed ? "failed" : ""}>
                    <td>{c.stage}{c.error ? <div className="small warnline">{c.error}</div> : null}</td>
                    <td>{c.model}</td>
                    <td>{c.source}</td>
                    <td className="num">{fmtNum(c.attempts)} / {fmtNum(c.failed_attempts)}</td>
                    <td className="num">{fmtSec(c.duration_s)}</td>
                    <td className="num">{c.prompt_tokens === null ? "—" : fmtNum(c.prompt_tokens)}</td>
                    <td className="num">{c.output_tokens === null ? "—" : fmtNum(c.output_tokens)}</td>
                    <td className="num">{c.thinking_tokens === null ? "—" : fmtNum(c.thinking_tokens)}</td>
                    <td className="num">{c.total_tokens === null ? "—" : fmtNum(c.total_tokens)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );
}

export function Monitor() {
  return (
    <>
      <RunScreen title="Монитор прогона" subtitle={`${STAGES.length} этапов конвейера, паспорт, обращения к модели и расход`} provenance>
        {(d) => (d.run ? <Detail run={d.run} runId={d.meta.id} /> : <Empty title="Нет данных" />)}
      </RunScreen>
      <Jobs />
    </>
  );
}
