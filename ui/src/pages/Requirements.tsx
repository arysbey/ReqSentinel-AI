import { useMemo, useState } from "react";
import { AssuranceTag, Empty, RunScreen, SeverityTag } from "../components";
import {
  ASSURANCE_LABEL, KIND_LABEL, SEVERITY_LABEL, SEVERITY_RANK, STATUS_SYMBOL, criterionLabel, fmtNum, isConfirmed,
} from "../labels";
import { href, navigate } from "../router";
import type { Assessment, Finding, RunData } from "../types";

function Table({ run }: { run: RunData }) {
  const [q, setQ] = useState("");
  const [kind, setKind] = useState("");
  const [defects, setDefects] = useState("");
  const [assurance, setAssurance] = useState("");
  const [severity, setSeverity] = useState("");

  const byReq = useMemo(() => {
    const m = new Map<string, Finding[]>();
    for (const f of run.findings) for (const id of f.requirement_ids) m.set(id, [...(m.get(id) ?? []), f]);
    return m;
  }, [run]);
  const reviews = useMemo(() => new Map(run.reviews.map((r) => [r.requirement_id, r])), [run]);
  const criteria = useMemo(() => {
    const seen: string[] = [];
    for (const r of run.reviews) for (const a of r.assessments) if (!seen.includes(a.criterion)) seen.push(a.criterion);
    return seen;
  }, [run]);
  const kinds = useMemo(() => [...new Set(run.requirements.map((r) => r.kind))], [run]);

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
    return true;
  });

  const cell = (a: Assessment | undefined) => {
    if (!a) return <span className="st muted" title="не проверялось">·</span>;
    const s = STATUS_SYMBOL[a.status];
    return <span className={"st " + s.tone} title={s.label + (a.note ? ". " + a.note : "")} aria-label={s.label}>{s.sym}</span>;
  };

  return (
    <>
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
        <span className="muted small num" data-testid="req-count">Показано {fmtNum(rows.length)} из {fmtNum(run.requirements.length)}</span>
      </div>
      <p className="muted small">
        Статусы критериев: ✓ выполнено, ✗ нарушено, ? не определено, — неприменимо, · не проверялось. Доказанность замечаний указана для каждого.
      </p>
      {run.requirements.length === 0 ? (
        <Empty title="Требования не выделены">В этом прогоне нет выделенных требований.</Empty>
      ) : (
        <div className="table-wrap">
          <table className="data req-table">
            <thead>
              <tr>
                <th>№</th>
                <th>Требование</th>
                <th>Тип</th>
                {criteria.map((c) => <th key={c} className="crit-col" title={criterionLabel(c)}><span className="vtext">{criterionLabel(c)}</span></th>)}
                <th>Замечания</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => {
                const fs = [...(byReq.get(r.id) ?? [])].sort((a, b) => (SEVERITY_RANK[a.severity] ?? 9) - (SEVERITY_RANK[b.severity] ?? 9));
                const rev = reviews.get(r.id);
                const assess = new Map((rev?.assessments ?? []).map((a) => [a.criterion, a]));
                return (
                  <tr key={r.id} data-testid={"req-row-" + r.id} tabIndex={0} className="clickable"
                    onClick={() => navigate("/evidence", { r: r.id })}
                    onKeyDown={(e) => { if (e.key === "Enter") navigate("/evidence", { r: r.id }); }}>
                    <td className="nowrap"><strong>{r.id}</strong>{r.original_id ? <div className="muted small">{r.original_id}</div> : null}</td>
                    <td className="stmt">{r.statement}<div className="muted small">{r.spans[0]?.location ?? ""}</div></td>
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
                  </tr>
                );
              })}
            </tbody>
          </table>
          {rows.length === 0 ? <Empty title="Ничего не найдено">Измените условия фильтра.</Empty> : null}
        </div>
      )}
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
