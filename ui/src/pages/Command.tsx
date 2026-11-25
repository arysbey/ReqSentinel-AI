import { CountsBar, Empty, ErrorBox, ModeBadge, PageHeader, Spinner, VerdictBadge, commitShort } from "../components";
import { fmtDate, fmtNum, fmtSec } from "../labels";
import { href } from "../router";
import { useWorkspace } from "../store";

export function Command() {
  const { status, statusError, runs, runsLoaded, currentId, setCurrentId } = useWorkspace();
  return (
    <>
      <PageHeader title="Командный центр" subtitle="Состояние рабочего пространства и сохранённые прогоны" />
      {statusError && !status ? <ErrorBox error={statusError} /> : null}
      {!status && !statusError ? <Spinner label="Загрузка состояния…" /> : null}
      {status ? (
        <section className="grid cols-3" aria-label="Состояние рабочего пространства">
          <div className="card">
            <h2>Живой режим</h2>
            <p>
              <span className={"badge " + (status.live.enabled ? "ok" : "muted")} data-testid="live-state">
                {status.live.enabled ? "доступен" : "недоступен"}
              </span>
            </p>
            {status.live.reason ? <p className="muted" data-testid="live-reason">{status.live.reason}</p> : null}
            <dl className="kv">
              <dt>Ключ API на сервере</dt>
              <dd>{status.live.key_configured ? "задан" : "не задан"}</dd>
              <dt>Версия</dt>
              <dd>{status.version} · коммит {commitShort(status.git_commit)}{status.git_dirty ? " (+ изменения)" : ""}</dd>
            </dl>
          </div>
          <div className="card">
            <h2>Модель и лимиты</h2>
            <dl className="kv">
              <dt>Основная модель</dt>
              <dd>{status.model}</dd>
              <dt>Резервные</dt>
              <dd>{status.fallback_models.length ? status.fallback_models.join(", ") : "—"}</dd>
              <dt>Попытки (жёсткий лимит)</dt>
              <dd className="num">{fmtNum(status.limits.max_requests)}</dd>
              <dt>Токены (мягкий лимит)</dt>
              <dd className="num">{fmtNum(status.limits.max_total_tokens)}</dd>
              <dt>Ответ, токенов на попытку</dt>
              <dd className="num">{fmtNum(status.limits.max_output_tokens)}</dd>
            </dl>
            <p className="muted small">{status.limits.semantics}</p>
          </div>
          <div className="card">
            <h2>Квота</h2>
            <dl className="kv">
              <dt>Ближайший сброс</dt>
              <dd data-testid="quota-reset">{status.quota.next_reset.almaty}</dd>
            </dl>
            <p className="muted small">{status.quota.next_reset.rule}</p>
            <p className="muted small">{status.quota.note}</p>
            {status.quota.recorded_events.length === 0 ? (
              <p className="muted small">В сохранённых прогонах отказов по квоте не записано.</p>
            ) : (
              <ul className="plain small" data-testid="quota-events">
                {status.quota.recorded_events.map((q, i) => (
                  <li key={i}>
                    <strong>{q.run}</strong> · {fmtDate(q.started_at)} · {q.stage} · {q.model}
                    <div className="muted">{q.error}</div>
                  </li>
                ))}
              </ul>
            )}
          </div>
          <div className="card span-3 notice">
            <strong>Предупреждение о данных.</strong> {status.data_notice}
          </div>
        </section>
      ) : null}

      <h2 className="section-title">Сохранённые прогоны</h2>
      {!runsLoaded ? <Spinner label="Загрузка прогонов…" /> : null}
      {runsLoaded && runs.length === 0 ? (
        <Empty title="Сохранённых прогонов нет">Загрузите документ на экране «Документы».</Empty>
      ) : null}
      <div className="run-list">
        {runs.map((r) =>
          r.error ? (
            <div className="card run-card" key={r.id} data-testid={"run-card-" + r.id}>
              <strong>{r.id}</strong>
              <div className="alert crit">Результат не читается: {r.error}</div>
            </div>
          ) : (
            <article
              className={"card run-card" + (r.id === currentId ? " current" : "") + (r.mode !== "LIVE" ? " notlive" : "")}
              key={r.id}
              data-testid={"run-card-" + r.id}
            >
              <div className="rc-head">
                <div>
                  <div className="rc-id">{r.id}</div>
                  <div className="rc-title">{r.title}</div>
                </div>
                <div className="badges">
                  <ModeBadge mode={r.mode} />
                  <VerdictBadge verdict={r.verdict} />
                </div>
              </div>
              <div className="muted small">
                {r.kind === "historical" ? "Исторический прогон" : "Прогон рабочего пространства"} · {r.model} · коммит {commitShort(r.git_commit)}
                {r.git_dirty ? " (+ изменения)" : ""} · {fmtDate(r.started_at)} · {r.document_name} · {fmtSec(r.duration_s)}
              </div>
              {r.mode !== "LIVE" ? (
                <div className="muted small">
                  {r.mode === "REPLAY"
                    ? "REPLAY: воспроизведение записанных ответов, не живой вывод LLM."
                    : "MOCK: модель не вызывалась, не является анализом."}
                </div>
              ) : null}
              {r.counts ? <CountsBar counts={r.counts} /> : null}
              {r.incomplete_reasons && r.incomplete_reasons.length ? (
                <ul className="plain small warnline">
                  {r.incomplete_reasons.map((x, i) => <li key={i}>{x}</li>)}
                </ul>
              ) : null}
              <div className="actions">
                {r.id === currentId ? (
                  <span className="badge cur">Текущий прогон</span>
                ) : (
                  <button type="button" className="btn" onClick={() => setCurrentId(r.id)} data-testid={"select-" + r.id}>
                    Сделать текущим
                  </button>
                )}
                <a className="btn ghost" href={href("/reports")} onClick={() => setCurrentId(r.id)}>Отчёт</a>
                <a className="btn ghost" href={href("/requirements")} onClick={() => setCurrentId(r.id)}>Требования</a>
              </div>
            </article>
          ),
        )}
      </div>
    </>
  );
}
