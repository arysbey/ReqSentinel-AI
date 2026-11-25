import {
  assuranceParts, criterionRows, nextAction, requirementParts, savedStages, severityRows, stageParts,
  STAGE_STATE_ICON, STAGE_STATE_LABEL, STATUS_ORDER, STATUS_PART, SEV_COLOR,
} from "../analytics";
import {
  BarList, Empty, ErrorBox, Icon, ModeBadge, Note, PageHeader, SegBar, Spinner, Stat, Term, VerdictBadge, commitShort,
} from "../components";
import { MODE_NOTE, STATUS_SYMBOL, VERDICT_LABEL, criterionLabel, fmtBytes, fmtDate, fmtNum, fmtSec, verdictTone } from "../labels";
import { usePrefs } from "../prefs";
import { href } from "../router";
import { useWorkspace } from "../store";
import { TOUR, startTour } from "../tour";
import type { RunCard, RunDetail, StatusInfo } from "../types";

const VERDICT_ICON: Record<string, string> = { ok: "done", warn: "alert", crit: "failed", muted: "pending" };

function Hero({ d, status }: { d: RunDetail | null; status: StatusInfo | null }) {
  const meta = d?.meta;
  const run = d?.run ?? null;
  const counts = meta?.counts;
  const action = nextAction({
    run, mode: meta?.mode, verdict: meta?.verdict, status,
    confirmed: counts?.confirmed ?? 0, unverified: counts?.unverified ?? 0, questions: counts?.questions ?? 0,
  });
  if (!d || !meta || !run) {
    return (
      <section className="hero" data-tour="hero" aria-label="Текущий документ">
        <div className="overline">Документ не выбран</div>
        <div className="hero-title">Сохранённых результатов пока нет</div>
        <p className="soft">Командный центр показывает итог анализа одного документа. Загрузите документ или сохраните прогон командой review.</p>
        <NextStep a={action} />
      </section>
    );
  }
  const tone = verdictTone(meta.verdict);
  const stages = savedStages(run);
  const absent = stages.filter((s) => s.state === "skipped").length;
  const incomplete = run.passport.incomplete_reasons.length;
  const reviewed = run.reviews.filter((r) => r.reviewed).length;
  return (
    <section className="hero" data-tour="hero" aria-label="Итог анализа документа" data-testid="hero">
      <div className="hero-top">
        <div className="hero-doc">
          <div className="overline">{meta.kind === "historical" ? "Исторический прогон" : "Прогон рабочего пространства"} · документ</div>
          <h2 className="hero-title" data-testid="hero-title">{meta.title ?? meta.document_name}</h2>
          <div className="hero-meta">
            <span><Icon name="doc" size={14} />{run.document.name}</span>
            <span>{run.document.format.toUpperCase()} · {fmtBytes(run.document.size_bytes)}</span>
            {run.document.pages ? <span>{run.document.pages} стр.</span> : null}
            {run.document.line_count ? <span>{fmtNum(run.document.line_count)} строк</span> : null}
            <span><Icon name="list" size={14} />{fmtNum(run.requirements.length)} требований</span>
            <span><Icon name="cpu" size={14} />{meta.model}</span>
            <span><Icon name="clock" size={14} />{fmtDate(meta.started_at)}</span>
            <span title={run.passport.document_sha256}><Icon name="hash" size={14} /><span className="mono">{run.passport.document_sha256.slice(0, 12)}</span></span>
          </div>
        </div>
        <div className="verdict-panel">
          <div className={"verdict-word " + tone} data-testid="hero-verdict">
            <Icon name={VERDICT_ICON[tone]} size={22} />
            {meta.verdict ? VERDICT_LABEL[meta.verdict] ?? meta.verdict : "Вывод не сформирован"}
          </div>
          <div className="completeness" data-testid="hero-completeness">
            <Icon name={incomplete ? "alert" : "check"} size={15} />
            {incomplete ? `Анализ неполный: причин ${incomplete}` : "Анализ завершён" + (absent ? ` · этапов нет в этой версии: ${absent}` : " · все 8 этапов")}
          </div>
          <div className="badges"><ModeBadge mode={meta.mode} /></div>
        </div>
      </div>
      {meta.mode !== "LIVE" && meta.mode ? <Note tone="warn">{MODE_NOTE[meta.mode]}</Note> : null}
      {run.readiness?.reasons.length ? (
        <details className="reasons-peek">
          <summary>Почему такой вывод <span className="muted">· {run.readiness.reasons.length}</span></summary>
          <ul className="plain small">{run.readiness.reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>
          <p className="muted xs">Вердикт и счётчики вычисляет код по проверенным замечаниям; модель их не задаёт. Проверено требований: {reviewed} из {run.requirements.length}.</p>
        </details>
      ) : null}
      <NextStep a={action} />
    </section>
  );
}

function NextStep({ a }: { a: ReturnType<typeof nextAction> }) {
  return (
    <div className="next-action" data-testid="next-action">
      <span className="na-icon" aria-hidden="true"><Icon name={a.icon} size={18} /></span>
      <div>
        <div className="overline">Рекомендуемое действие</div>
        <div className="na-title">{a.title}</div>
        <div className="na-text">{a.text}</div>
      </div>
      <a className="btn primary" href={href(a.href)}>{a.cta}<Icon name="next" size={15} /></a>
    </div>
  );
}

function Kpis({ d }: { d: RunDetail }) {
  const c = d.meta.counts;
  const run = d.run;
  if (!c) return null;
  const important = run.findings.filter((f) => f.category === "defect" && (f.severity === "critical" || f.severity === "major"));
  const importantConfirmed = important.filter((f) => f.assurance === "established_by_rule" || f.assurance === "critic_supported").length;
  const reviewed = run.reviews.filter((r) => r.reviewed).length;
  return (
    <section className="stats" aria-label="Ключевые показатели" data-testid="kpis">
      <Stat icon="confirmed" label="Подтверждённые дефекты" value={fmtNum(c.confirmed)} tone={c.confirmed ? "crit" : "ok"} href={href("/evidence")}
        sub={`программно ${c.established} · критиком ${c.critic_supported}`} testId="kpi-confirmed" />
      <Stat icon="candidate" label={<Term tip="Замечание с найденной цитатой, которое семантическая проверка не подтвердила и не опровергла. Это не дефект, пока его не подтвердит человек.">Непроверенные кандидаты</Term>}
        value={fmtNum(c.unverified)} tone="warn" href={href("/evidence")} sub="не дефекты до проверки человеком" testId="kpi-unverified" />
      <Stat icon="question" label="Вопросы владельцу" value={fmtNum(c.questions)} tone="violet" href={href("/decisions")} sub="решить по тексту нельзя" testId="kpi-questions" />
      <Stat icon="risk" label="Важные риски" value={fmtNum(important.length)} tone="crit" href={href("/requirements")}
        sub={`критичных и существенных, включая кандидатов · подтверждено ${importantConfirmed}`} testId="kpi-risks" />
      <Stat icon="layers" label="Покрытие требований" value={`${reviewed} из ${run.requirements.length}`} tone="info" href={href("/requirements")}
        sub="проверены по 9 критериям" testId="kpi-coverage" />
    </section>
  );
}

function Charts({ d }: { d: RunDetail }) {
  const run = d.run;
  const sev = severityRows(run);
  const crit = criterionRows(run);
  const stages = savedStages(run);
  const anyDefects = sev.some((r) => r.total > 0);
  return (
    <div className="dash-grid">
      <section className="card w-7" aria-labelledby="ch-sev" data-testid="chart-severity">
        <div className="card-head"><h2 id="ch-sev">Дефекты по серьёзности</h2><span className="muted small">штриховка — кандидаты без подтверждения</span></div>
        {anyDefects ? (
          <>
            <BarList label="Дефекты по серьёзности" items={sev.map((r) => ({
              key: r.severity, label: r.label, display: fmtNum(r.total),
              parts: [
                { key: "c", label: "подтверждено", value: r.confirmed, color: SEV_COLOR[r.severity] },
                { key: "u", label: "кандидаты", value: r.candidates, color: SEV_COLOR[r.severity], hatch: true },
              ],
            }))} />
            <ul className="legend-list" style={{ marginTop: 10 }}>
              <li><i className="key" style={{ backgroundColor: "var(--text-3)" }} />подтверждено</li>
              <li><i className="key hatch" style={{ backgroundColor: "var(--text-3)" }} />кандидат, не проверен</li>
            </ul>
          </>
        ) : <p className="muted">Опубликованных дефектов нет.</p>}
      </section>
      <section className="card w-5" aria-labelledby="ch-as" data-testid="chart-assurance">
        <div className="card-head"><h2 id="ch-as">Степень подтверждения</h2><span className="muted small">дефекты и отклонённые кандидаты</span></div>
        <SegBar label="Степень подтверждения дефектов" parts={assuranceParts(run)} />
      </section>
      <section className="card w-7" aria-labelledby="ch-cr" data-testid="chart-criteria">
        <div className="card-head"><h2 id="ch-cr">Покрытие критериев</h2><span className="muted small">оценки по требованиям, ISO/IEC/IEEE 29148</span></div>
        {crit.length ? (
          <>
            <BarList label="Оценки требований по критериям" items={crit.map((row) => ({
              key: row.criterion, label: criterionLabel(row.criterion), display: (row.counts.FAIL ?? 0) ? "нарушено " + row.counts.FAIL : "—",
              parts: STATUS_ORDER.map((s) => ({ key: s, label: STATUS_PART[s].label, value: row.counts[s] ?? 0, color: STATUS_PART[s].color, hatch: STATUS_PART[s].hatch })),
            }))} />
            <ul className="legend-list" style={{ marginTop: 10 }}>
              {STATUS_ORDER.map((s) => <li key={s}><i className={"key" + (STATUS_PART[s].hatch ? " hatch" : "")} style={{ backgroundColor: STATUS_PART[s].color }} />{STATUS_SYMBOL[s].sym} {STATUS_PART[s].label}</li>)}
            </ul>
          </>
        ) : <p className="muted">Оценок по критериям нет: требования не проверялись моделью.</p>}
        {run.set_assessments.length ? (
          <>
            <h3 className="small strong" style={{ margin: "16px 0 8px" }}>Критерии набора</h3>
            <div className="crit-grid">
              {run.set_assessments.map((a) => (
                <div className={"crit-chip st-" + a.status} key={a.criterion} title={a.note ?? ""}>
                  <span>{criterionLabel(a.criterion).replace("Набор: ", "")}</span>
                  <span className={"st " + STATUS_SYMBOL[a.status]?.tone} aria-label={STATUS_SYMBOL[a.status]?.label}>{STATUS_SYMBOL[a.status]?.sym ?? a.status}</span>
                </div>
              ))}
            </div>
          </>
        ) : null}
      </section>
      <section className="card w-5" aria-labelledby="ch-rq" data-testid="chart-requirements">
        <div className="card-head"><h2 id="ch-rq">Состояние требований</h2><span className="muted small">каждое учтено один раз</span></div>
        <SegBar label="Состояние требований после анализа" parts={requirementParts(run)} />
        {run.readiness?.fix_first.length ? (
          <>
            <h3 className="small strong" style={{ margin: "16px 0 8px" }}>Исправить в первую очередь</h3>
            <ol className="fix-list" data-testid="fix-first">
              {run.readiness.fix_first.slice(0, 5).map((id, i) => {
                const f = run.findings.find((x) => x.id === id);
                return (
                  <li key={id}>
                    <span className="n">{i + 1}</span>
                    <span className="small">
                      <a href={href("/evidence", { f: id })}><span className="mono">{id}</span> · {f?.title ?? "замечание"}</a>
                      {f && f.assurance === "unverified" ? <span className="muted"> · кандидат, не подтверждён</span> : null}
                    </span>
                  </li>
                );
              })}
            </ol>
          </>
        ) : null}
      </section>
      <section className="card w-12" aria-labelledby="ch-st" data-testid="chart-stages">
        <div className="card-head">
          <h2 id="ch-st">Этапы анализа</h2>
          <a className="btn ghost sm" href={href("/monitor")}>Монитор прогона<Icon name="next" size={14} /></a>
        </div>
        <ol className="stage-strip" aria-label="Этапы анализа этого прогона">
          {stages.map((s, i) => (
            <li key={s.key} className={"sstep st-" + s.state} title={s.detail}>
              <span className="snode" aria-hidden="true"><Icon name={STAGE_STATE_ICON[s.state]} size={15} /></span>
              <span className="stitle"><span className="muted">{i + 1}.</span> {s.title}</span>
              <span className="sstate">{STAGE_STATE_LABEL[s.state]}</span>
            </li>
          ))}
        </ol>
        <SegBar thin label="Этапы по состоянию" parts={stageParts(stages)} unit="" />
      </section>
    </div>
  );
}

function Ops({ status }: { status: StatusInfo }) {
  const events = status.quota.recorded_events;
  return (
    <>
      {events.length ? (
        <Note tone="warn" testId="quota-alert">
          <strong>В сохранённых живых прогонах записаны отказы по квоте: {events.length}.</strong> Последний — {events[0].run}, {fmtDate(events[0].started_at)},
          этап {events[0].stage}, модель {events[0].model}. Перед живым запуском проверьте остаток в Google AI Studio.
        </Note>
      ) : null}
      <details className="card ops" data-testid="ops">
        <summary>
          <Icon name="cpu" />
          <span className="strong">Сервер, модель и квота</span>
          <span className={"badge " + (status.live.enabled ? "ok" : "muted")} data-testid="live-state">{status.live.enabled ? "доступен" : "недоступен"}</span>
          <span className="muted small ops-reset">Сброс квоты: <span data-testid="quota-reset">{status.quota.next_reset.almaty}</span></span>
          <span className="spacer" />
          <span className="muted small">подробнее</span>
          <Icon name="down" className="chev" size={16} />
        </summary>
        {status.live.reason ? <p className="small soft ops-reason" data-testid="live-reason">{status.live.reason}</p> : null}
        <div className="ops-body grid cols-3">
          <div>
            <h3 className="small strong">Живой режим</h3>
            <dl className="kv small">
              <dt>Ключ API на сервере</dt><dd>{status.live.key_configured ? "задан" : "не задан"}</dd>
              <dt>Разрешён сервером</dt><dd>{status.live.allowed_by_server ? "да" : "нет"}</dd>
              <dt>Версия</dt><dd>{status.version} · коммит {commitShort(status.git_commit)}{status.git_dirty ? " (+ изменения)" : ""}</dd>
            </dl>
          </div>
          <div>
            <h3 className="small strong">Модель и лимиты</h3>
            <dl className="kv small">
              <dt>Основная модель</dt><dd>{status.model}</dd>
              <dt>Резервные</dt><dd>{status.fallback_models.length ? status.fallback_models.join(", ") : "—"}</dd>
              <dt>Попытки (жёсткий лимит)</dt><dd className="num">{fmtNum(status.limits.max_requests)}</dd>
              <dt>Токены (мягкий лимит)</dt><dd className="num">{fmtNum(status.limits.max_total_tokens)}</dd>
              <dt>Ответ, токенов на попытку</dt><dd className="num">{fmtNum(status.limits.max_output_tokens)}</dd>
            </dl>
            <p className="muted xs">{status.limits.semantics}</p>
          </div>
          <div>
            <h3 className="small strong">Квота</h3>
            <p className="muted xs">{status.quota.next_reset.rule}</p>
            <p className="muted xs">{status.quota.note}</p>
            {events.length === 0 ? (
              <p className="muted xs">В сохранённых прогонах отказов по квоте не записано.</p>
            ) : (
              <ul className="plain xs" data-testid="quota-events">
                {events.map((q, i) => (
                  <li key={i}><strong>{q.run}</strong> · {fmtDate(q.started_at)} · {q.stage} · {q.model}<div className="muted">{q.error}</div></li>
                ))}
              </ul>
            )}
          </div>
        </div>
        <Note tone="muted"><strong>Предупреждение о данных.</strong> {status.data_notice}</Note>
      </details>
    </>
  );
}

function RunCardView({ r, current, onSelect }: { r: RunCard; current: boolean; onSelect: () => void }) {
  if (r.error) {
    return (
      <div className="card run-card" data-testid={"run-card-" + r.id}>
        <strong>{r.id}</strong>
        <div className="alert crit"><Icon name="alert" /><div>Результат не читается: {r.error}</div></div>
      </div>
    );
  }
  return (
    <article className={"card run-card" + (current ? " current" : "") + (r.mode !== "LIVE" ? " notlive" : "")} data-testid={"run-card-" + r.id}>
      <div className="rc-head">
        <div style={{ minWidth: 0 }}>
          <div className="rc-id">{r.id}</div>
          <div className="rc-title">{r.title}</div>
        </div>
        <div className="badges"><ModeBadge mode={r.mode} /><VerdictBadge verdict={r.verdict} /></div>
      </div>
      <div className="muted small">
        {r.kind === "historical" ? "Исторический прогон" : "Прогон рабочего пространства"} · {r.model} · коммит {commitShort(r.git_commit)}
        {r.git_dirty ? " (+ изменения)" : ""} · {fmtDate(r.started_at)} · {r.document_name} · {fmtSec(r.duration_s)}
      </div>
      {r.mode !== "LIVE" ? (
        <div className="small warnline rc-mode">
          <Icon name="alert" size={14} />
          {r.mode === "REPLAY" ? "REPLAY: воспроизведение записанных ответов, не живой вывод LLM." : "MOCK: модель не вызывалась, не является анализом."}
        </div>
      ) : null}
      {r.counts ? (
        <div className="rc-counts small">
          <span><b>{fmtNum(r.counts.confirmed)}</b> подтверждено</span>
          <span className="cand"><b>{fmtNum(r.counts.unverified)}</b> кандидатов</span>
          <span><b>{fmtNum(r.counts.questions)}</b> вопросов</span>
          <span><b>{fmtNum(r.counts.requirements)}</b> требований</span>
        </div>
      ) : null}
      {r.incomplete_reasons && r.incomplete_reasons.length ? (
        <details className="small warnline"><summary>Причины неполноты: {r.incomplete_reasons.length}</summary>
          <ul className="plain">{r.incomplete_reasons.map((x, i) => <li key={i}>{x}</li>)}</ul>
        </details>
      ) : null}
      <div className="actions">
        {current ? <span className="badge cur"><Icon name="check" size={13} />Текущий прогон</span> : (
          <button type="button" className="btn sm" onClick={onSelect} data-testid={"select-" + r.id}>Сделать текущим</button>
        )}
        <a className="btn ghost sm" href={href("/reports")} onClick={onSelect}>Отчёт</a>
        <a className="btn ghost sm" href={href("/requirements")} onClick={onSelect}>Требования</a>
      </div>
    </article>
  );
}

export function Command() {
  const { status, statusError, runs, runsLoaded, currentId, setCurrentId, detail, detailLoading, detailError } = useWorkspace();
  const { prefs, set } = usePrefs();
  return (
    <>
      <PageHeader title="Командный центр" subtitle="Итог анализа текущего документа: вывод, доказанные дефекты, кандидаты и следующий шаг"
        actions={<>
          <a className="btn" href={href("/reports")}><Icon name="report" size={16} />Отчёт</a>
          <a className="btn primary" href={href("/studio")} data-testid="cta-upload"><Icon name="doc" size={16} />Новый документ</a>
        </>} />
      {!prefs.tourSeen ? (
        <div className="invite" data-testid="tour-invite">
          <Icon name="play" />
          <div className="grow"><strong>Впервые здесь?</strong> <span className="soft">Короткий обзор из {TOUR.length} шагов покажет загрузку, доказательства, граф и выгрузку отчёта.</span></div>
          <button type="button" className="btn primary sm" onClick={startTour}>Начать обзор</button>
          <button type="button" className="btn ghost sm" onClick={() => set("tourSeen", true)}>Не показывать</button>
        </div>
      ) : null}
      {statusError && !status ? <ErrorBox error={statusError} /> : null}
      {detailError ? <ErrorBox error={detailError} /> : null}
      {!runsLoaded || (detailLoading && !detail) ? <Spinner label="Загрузка результата…" /> : (
        <>
          <Hero d={detail} status={status} />
          {detail ? <><Kpis d={detail} /><Charts d={detail} /></> : null}
        </>
      )}
      {!status && !statusError ? <Spinner label="Загрузка состояния сервера…" shape="line" /> : null}
      {status ? <Ops status={status} /> : null}

      <h2 className="section-title">Сохранённые прогоны <span className="muted small">{runs.length}</span></h2>
      {runsLoaded && runs.length === 0 ? <Empty title="Сохранённых прогонов нет">Загрузите документ на экране «Документы».</Empty> : null}
      <div className="run-list cols">
        {runs.map((r) => <RunCardView key={r.id} r={r} current={r.id === currentId} onSelect={() => setCurrentId(r.id)} />)}
      </div>
    </>
  );
}
