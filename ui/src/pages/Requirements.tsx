import { useCallback, useMemo, useState } from "react";
import { REQ_STATE, requirementStates, type ReqState } from "../analytics";
import { AssuranceTag, Drawer, Empty, Icon, RunScreen, SeverityTag } from "../components";
import {
  ASSURANCE_LABEL, KIND_LABEL, SEVERITY_LABEL, SEVERITY_RANK, STATUS_SYMBOL, criterionLabel, fmtNum, isConfirmed,
} from "../labels";
import { href, navigate, useRoute } from "../router";
import type { Assessment, Finding, RunData } from "../types";

function RequirementDrawer({ run, id, onClose }: { run: RunData; id: string; onClose: () => void }) {
  const r = run.requirements.find((x) => x.id === id);
  const review = run.reviews.find((x) => x.requirement_id === id);
  const linked = run.findings.filter((f) => f.requirement_ids.includes(id))
    .sort((a, b) => (SEVERITY_RANK[a.severity] ?? 9) - (SEVERITY_RANK[b.severity] ?? 9));
  return (
    <Drawer title={r ? r.id + (r.original_id ? " · " + r.original_id : "") : id} onClose={onClose} testId="req-drawer">
      {!r ? <p className="muted">Требование {id} не найдено в этом прогоне.</p> : (
        <>
          <div className="badges">
            <span className="badge muted">{KIND_LABEL[r.kind] ?? r.kind}</span>
            {r.original_id ? <span className={"badge " + (r.original_id_verified ? "ok" : "warn")}>
              <Icon name={r.original_id_verified ? "check" : "alert"} size={13} />номер {r.original_id} {r.original_id_verified ? "найден в тексте" : "не найден в тексте"}
            </span> : null}
            {review && !review.reviewed ? <span className="badge warn"><Icon name="alert" size={13} />моделью не проверено</span> : null}
          </div>
          <p className="req-statement" data-testid="req-drawer-statement">{r.statement}</p>
          <h3>Где в документе</h3>
          <ul className="bare rel-list">
            {r.spans.map((s, i) => <li key={i}><Icon name="doc" size={14} /><span className="small">{s.location}</span></li>)}
          </ul>
          <div className="actions">
            <a className="btn primary sm" href={href("/evidence", { r: r.id })}><Icon name="search" size={15} />Открыть в документе</a>
            <a className="btn sm" href={href("/graph")}><Icon name="graph" size={15} />Граф связей</a>
          </div>
          <h3>Замечания · {linked.length}</h3>
          {linked.length === 0 ? <p className="muted small">Опубликованных замечаний к требованию нет.</p> : (
            <ul className="bare rel-list">
              {linked.map((f) => (
                <li key={f.id}>
                  <a href={href("/evidence", { f: f.id })}><span className="mono">{f.id}</span> · {f.title}</a>
                  <SeverityTag value={f.severity} /><AssuranceTag value={f.assurance} />
                </li>
              ))}
            </ul>
          )}
          <h3>Оценки по критериям</h3>
          {review?.assessments.length ? (
            <table className="data">
              <thead><tr><th scope="col">Критерий</th><th scope="col">Статус</th><th scope="col">Пояснение</th></tr></thead>
              <tbody>
                {review.assessments.map((a) => {
                  const s = STATUS_SYMBOL[a.status];
                  return (
                    <tr key={a.criterion}>
                      <td className="nowrap">{criterionLabel(a.criterion)}</td>
                      <td className="nowrap"><span className={"st " + s.tone}>{s.sym}</span> {s.label.split(" — ")[1] ?? s.label}</td>
                      <td className="small soft">{a.note ?? (a.finding_ids.length ? a.finding_ids.join(", ") : "—")}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          ) : <p className="muted small">Оценок нет.</p>}
        </>
      )}
    </Drawer>
  );
}

function Table({ run }: { run: RunData }) {
  const route = useRoute();
  const open = route.params.get("r");
  const [q, setQ] = useState("");
  const [kind, setKind] = useState("");
  const [defects, setDefects] = useState("");
  const [assurance, setAssurance] = useState("");
  const [severity, setSeverity] = useState("");
  const [state, setState] = useState<ReqState | "">("");
  const closeDrawer = useCallback(() => navigate("/requirements"), []);

  const byReq = useMemo(() => {
    const m = new Map<string, Finding[]>();
    for (const f of run.findings) for (const id of f.requirement_ids) m.set(id, [...(m.get(id) ?? []), f]);
    return m;
  }, [run]);
  const states = useMemo(() => requirementStates(run), [run]);
  const reviews = useMemo(() => new Map(run.reviews.map((r) => [r.requirement_id, r])), [run]);
  const criteria = useMemo(() => {
    const seen: string[] = [];
    for (const r of run.reviews) for (const a of r.assessments) if (!seen.includes(a.criterion)) seen.push(a.criterion);
    return seen;
  }, [run]);
  const kinds = useMemo(() => [...new Set(run.requirements.map((r) => r.kind))], [run]);
  const stateCounts = useMemo(() => {
    const c = new Map<ReqState, number>();
    for (const s of states.values()) c.set(s, (c.get(s) ?? 0) + 1);
    return c;
  }, [states]);

  const rows = run.requirements.filter((r) => {
    const fs = byReq.get(r.id) ?? [];
    const text = (r.id + " " + (r.original_id ?? "") + " " + r.statement).toLowerCase();
    if (q && !text.includes(q.toLowerCase())) return false;
    if (kind && r.kind !== kind) return false;
    const defectFs = fs.filter((f) => f.category === "defect");
    if (defects === "yes" && defectFs.length === 0) return false;
    if (defects === "no" && defectFs.length > 0) return false;
    if (assurance === "confirmed" && !fs.some((f) => isConfirmed(f.assurance))) return false;
    if (assurance === "unverified" && !fs.some((f) => f.assurance === "unverified")) return false;
    if (severity && !fs.some((f) => f.severity === severity)) return false;
    if (state && states.get(r.id) !== state) return false;
    return true;
  });
  const filtered = Boolean(q || kind || defects || assurance || severity || state);
  const reset = () => { setQ(""); setKind(""); setDefects(""); setAssurance(""); setSeverity(""); setState(""); };

  const cell = (a: Assessment | undefined) => {
    if (!a) return <span className="st muted" title="не проверялось">·</span>;
    const s = STATUS_SYMBOL[a.status];
    return <span className={"st " + s.tone} title={s.label + (a.note ? ". " + a.note : "")} aria-label={s.label}>{s.sym}</span>;
  };

  return (
    <>
      <div className="chips state-chips" role="group" aria-label="Состояние требований">
        <button type="button" className="chip" aria-pressed={state === ""} onClick={() => setState("")} data-testid="state-all">
          Все <span className="count">{fmtNum(run.requirements.length)}</span>
        </button>
        {(Object.keys(REQ_STATE) as ReqState[]).filter((k) => stateCounts.get(k)).map((k) => (
          <button key={k} type="button" className="chip" aria-pressed={state === k} onClick={() => setState(state === k ? "" : k)} data-testid={"state-" + k}>
            <i className={"key" + (REQ_STATE[k].hatch ? " hatch" : "")} style={{ backgroundColor: REQ_STATE[k].color }} aria-hidden="true" />
            {REQ_STATE[k].label} <span className="count">{fmtNum(stateCounts.get(k) ?? 0)}</span>
          </button>
        ))}
      </div>
      <div className="filters" role="search" aria-label="Фильтры требований">
        <input type="search" placeholder="Поиск по тексту и номеру" aria-label="Поиск" value={q} onChange={(e) => setQ(e.target.value)} data-testid="filter-search" />
        <select aria-label="Тип требования" value={kind} onChange={(e) => setKind(e.target.value)} data-testid="filter-kind">
          <option value="">Все типы</option>
          {kinds.map((k) => <option key={k} value={k}>{KIND_LABEL[k] ?? k}</option>)}
        </select>
        <select aria-label="Наличие дефектов" value={defects} onChange={(e) => setDefects(e.target.value)} data-testid="filter-defects">
          <option value="">Дефекты: любые</option>
          <option value="yes">Есть дефекты (в т. ч. кандидаты)</option>
          <option value="no">Без дефектов</option>
        </select>
        <select aria-label="Доказанность" value={assurance} onChange={(e) => setAssurance(e.target.value)} data-testid="filter-assurance">
          <option value="">Доказанность: любая</option>
          <option value="confirmed">Есть подтверждённые</option>
          <option value="unverified">Есть кандидаты (не подтверждены)</option>
        </select>
        <select aria-label="Серьёзность" value={severity} onChange={(e) => setSeverity(e.target.value)} data-testid="filter-severity">
          <option value="">Серьёзность: любая</option>
          {Object.entries(SEVERITY_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
        {filtered ? <button type="button" className="btn ghost sm" onClick={reset} data-testid="filter-reset"><Icon name="close" size={14} />Сбросить</button> : null}
        <span className="spacer" />
        <span className="muted small num" data-testid="req-count" aria-live="polite">Показано {fmtNum(rows.length)} из {fmtNum(run.requirements.length)}</span>
      </div>
      <p className="muted small legend-line">
        <span><b className="st ok">✓</b> выполнено</span> <span><b className="st crit">✗</b> нарушено</span> <span><b className="st warn">?</b> не определено</span>
        <span><b className="st muted">—</b> неприменимо</span> <span><b className="st muted">·</b> не проверялось</span>
        <span>Строка открывает требование в документе; кнопка <Icon name="external" size={13} /> — карточку.</span>
      </p>
      {run.requirements.length === 0 ? (
        <Empty title="Требования не выделены">В этом прогоне нет выделенных требований.</Empty>
      ) : (
        <div className="table-wrap tall">
          <table className="data req-table">
            <thead>
              <tr>
                <th scope="col">№</th>
                <th scope="col">Требование</th>
                <th scope="col">Тип</th>
                {criteria.map((c) => <th key={c} scope="col" className="crit-col" title={criterionLabel(c)}><span className="vtext">{criterionLabel(c)}</span></th>)}
                <th scope="col">Замечания</th>
                <th scope="col"><span className="sr">Карточка</span></th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => {
                const fs = [...(byReq.get(r.id) ?? [])].sort((a, b) => (SEVERITY_RANK[a.severity] ?? 9) - (SEVERITY_RANK[b.severity] ?? 9));
                const rev = reviews.get(r.id);
                const assess = new Map((rev?.assessments ?? []).map((a) => [a.criterion, a]));
                const st = states.get(r.id);
                return (
                  <tr key={r.id} data-testid={"req-row-" + r.id} tabIndex={0} className={"clickable rs-" + st}
                    onClick={() => navigate("/evidence", { r: r.id })}
                    onKeyDown={(e) => { if (e.key === "Enter" && e.target === e.currentTarget) navigate("/evidence", { r: r.id }); }}>
                    <td className="nowrap"><span className="req-id">{r.id}</span>{r.original_id ? <div className="muted small">{r.original_id}</div> : null}</td>
                    <td className="stmt">{r.statement}<span className="loc">{r.spans[0]?.location ?? ""}</span></td>
                    <td className="nowrap small">{KIND_LABEL[r.kind] ?? r.kind}</td>
                    {criteria.map((c) => <td key={c} className="crit-col">{cell(assess.get(c))}</td>)}
                    <td className="findings-col">
                      {fs.length === 0 ? <span className="muted small">нет</span> : fs.map((f) => (
                        <a key={f.id} className={"fchip a-" + f.assurance} href={href("/evidence", { f: f.id })} onClick={(e) => e.stopPropagation()}
                          title={f.title + " · " + ASSURANCE_LABEL[f.assurance]}>
                          {f.id} <SeverityTag value={f.severity} /> <AssuranceTag value={f.assurance} />
                        </a>
                      ))}
                    </td>
                    <td className="row-actions">
                      <button type="button" className="btn ghost sm icon-only" aria-label={"Карточка требования " + r.id} title="Карточка требования"
                        onClick={(e) => { e.stopPropagation(); navigate("/requirements", { r: r.id }); }} data-testid={"req-open-" + r.id}>
                        <Icon name="external" size={15} />
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          {rows.length === 0 ? <Empty title="Ничего не найдено">Измените условия фильтра или <button type="button" className="btn ghost sm" onClick={reset}>сбросьте их</button>.</Empty> : null}
        </div>
      )}
      {open ? <RequirementDrawer run={run} id={open} onClose={closeDrawer} /> : null}
    </>
  );
}

export function Requirements() {
  return (
    <RunScreen title="Требования" subtitle="Выделенные требования, статусы критериев и связанные замечания">
      {(d) => <Table run={d.run} />}
    </RunScreen>
  );
}
