import { useState } from "react";
import { AssuranceTag, CategoryTag, Empty, RunScreen, SeverityTag } from "../components";
import { SEVERITY_RANK, fmtNum } from "../labels";
import { href } from "../router";
import type { Finding, RunData } from "../types";

type St = "open" | "progress" | "done";
const ST_LABEL: Record<St, string> = { open: "открыт", progress: "в работе", done: "решено" };

function load(key: string): Record<string, St> {
  try {
    const raw = window.localStorage.getItem(key);
    return raw ? (JSON.parse(raw) as Record<string, St>) : {};
  } catch {
    return {};
  }
}
function save(key: string, value: Record<string, St>): void {
  try {
    window.localStorage.setItem(key, JSON.stringify(value));
  } catch {
    /* storage unavailable: marks live only on this screen */
  }
}

function Queue({ run, runId }: { run: RunData; runId: string }) {
  const storeKey = "reqsentinel.decisions." + runId;
  const [marks, setMarks] = useState<Record<string, St>>(() => load(storeKey));
  const items = run.findings
    .filter((f) => f.category === "question" || f.owner_question)
    .sort((a, b) => (SEVERITY_RANK[a.severity] ?? 9) - (SEVERITY_RANK[b.severity] ?? 9));

  const set = (id: string, v: St) => {
    const next = { ...marks, [id]: v };
    setMarks(next);
    save(storeKey, next);
  };

  const place = (f: Finding) => f.evidence.find((e) => e.verified && e.span)?.span ?? null;

  if (items.length === 0) {
    return <Empty title="Вопросов владельцу нет">В этом прогоне нет замечаний с категорией «вопрос» и дефектов с вопросом владельцу.</Empty>;
  }
  return (
    <>
      <div className="alert muted-alert small" role="note">
        Отметки статуса — локальные, хранятся только в этом браузере и в отчёт не попадают. Варианты ответа — предложения, решение принимает владелец требований.
      </div>
      <p className="muted small num">Всего в очереди: {fmtNum(items.length)}</p>
      <div className="stack">
        {items.map((f) => {
          const q = f.owner_question;
          const sp = place(f);
          const st = marks[f.id] ?? "open";
          return (
            <article key={f.id} className={"card decision a-" + f.assurance + " st-" + st} data-testid={"decision-" + f.id}>
              <div className="badges">
                <span className="badge muted">{f.id}</span>
                <CategoryTag value={f.category} />
                <SeverityTag value={f.severity} />
                {f.category === "defect" ? <AssuranceTag value={f.assurance} full /> : null}
              </div>
              <h2>{q?.question ?? f.title}</h2>
              {q?.question ? <p className="muted small">Замечание: {f.title}</p> : null}
              {q?.why_it_matters ? <><h3>Почему это важно</h3><p>{q.why_it_matters}</p></> : null}
              {q && q.options.length ? (
                <>
                  <h3>Варианты (предложения, не решения)</h3>
                  <ol className="options">{q.options.map((o, i) => <li key={i}>{o}</li>)}</ol>
                </>
              ) : null}
              {q?.acceptance_scenario ? <><h3>Сценарий приёмки</h3><p>{q.acceptance_scenario}</p></> : null}
              {sp ? (
                <>
                  <h3>Место в документе</h3>
                  <blockquote className="quote">{sp.quote}<footer className="muted small">{sp.location}</footer></blockquote>
                </>
              ) : null}
              <div className="decision-foot">
                <a className="btn ghost" href={href("/evidence", { f: f.id })}>Доказательства</a>
                <div className="seg small" role="group" aria-label="Локальная отметка">
                  {(Object.keys(ST_LABEL) as St[]).map((k) => (
                    <button key={k} type="button" className={st === k ? "on" : ""} aria-pressed={st === k} onClick={() => set(f.id, k)} data-testid={"decision-" + f.id + "-" + k}>
                      {ST_LABEL[k]}
                    </button>
                  ))}
                </div>
                <span className="muted small">локальная отметка, в отчёт не попадает</span>
              </div>
            </article>
          );
        })}
      </div>
    </>
  );
}

export function Decisions() {
  return (
    <RunScreen title="Очередь решений" subtitle="Вопросы, на которые может ответить только владелец требований">
      {(d) => <Queue run={d.run} runId={d.meta.id} />}
    </RunScreen>
  );
}
