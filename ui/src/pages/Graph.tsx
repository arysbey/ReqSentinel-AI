import { useMemo, useState } from "react";
import { AssuranceTag, Empty, ErrorBox, RunScreen, SeverityTag, Spinner } from "../components";
import { FINDING_TYPE_LABEL, SEVERITY_LABEL, fmtNum } from "../labels";
import { href } from "../router";
import { useGraph, useWorkspace } from "../store";
import type { GraphData, GraphEdge, GraphNode } from "../types";

const W = 900;
const MAIN_H = 470; // area for requirements that are linked by findings
const CELL_W = 74; // grid of requirements without findings that link them
const CELL_H = 44;
const BAND_HEAD = 34;
const SEV_COLOR: Record<string, string> = { critical: "#d9625f", major: "#e0a84a", minor: "#5fb3c4", info: "#7f8ea3" };
const STATUS_LABEL: Record<string, string> = {
  established: "подтверждённая связь",
  candidate: "кандидат, не подтверждён",
  rejected: "отклонённый кандидат",
  relation: "пара для сравнения, не дефект",
  group: "замечание о группе требований",
};

interface P { x: number; y: number }
interface Layout { pos: Map<string, P>; height: number; bandTop: number | null; isolated: number }
type Status = "established" | "candidate" | "rejected" | "relation";

const isGroup = (e: GraphEdge) => e.kind === "group" && (e.members?.length ?? 0) > 2;
const hubKey = (index: number) => "hub:" + index;

/**
 * Deterministic layout (no randomness): requirements that no finding links are placed in document order in a band
 * below; linked requirements and the hubs of group findings get a Fruchterman-Reingold layout with a fixed start
 * on a circle and a fixed number of iterations. A group finding pulls its members through one hub, not through
 * a clique of pairwise springs.
 */
function layout(g: GraphData, all: GraphEdge[]): Layout {
  const pos = new Map<string, P>();
  const strong = all.map((e, index) => ({ e, index })).filter(({ e }) => e.status !== "rejected" && e.status !== "relation");
  const linked = new Set<string>();
  for (const { e } of strong) for (const m of isGroup(e) ? e.members ?? [] : [e.source, e.target]) linked.add(m);
  const connected = g.nodes.filter((n) => linked.has(n.id)).map((n) => n.id);
  const isolated = g.nodes.filter((n) => !linked.has(n.id)).map((n) => n.id);

  const mainH = connected.length ? MAIN_H : 0;
  const cols = Math.max(1, Math.floor((W - 32) / CELL_W));
  const rows = Math.ceil(isolated.length / cols);
  const bandTop = isolated.length ? mainH : null;
  const height = Math.max(mainH + (rows ? BAND_HEAD + rows * CELL_H : 0), 140);
  isolated.forEach((id, i) => {
    pos.set(id, { x: 16 + CELL_W / 2 + (i % cols) * CELL_W, y: mainH + BAND_HEAD + 8 + Math.floor(i / cols) * CELL_H });
  });

  const hubs = strong.filter(({ e }) => isGroup(e)).map(({ e, index }) => ({ e, key: hubKey(index) }));
  const ids = [...connected, ...hubs.map((h) => h.key)];
  const n = ids.length;
  if (n === 0) return { pos, height, bandTop, isolated: isolated.length };
  const cx = W / 2;
  const cy = mainH / 2;
  ids.forEach((id, i) => {
    const a = (2 * Math.PI * i) / n;
    pos.set(id, { x: cx + Math.cos(a) * W * 0.3, y: cy + Math.sin(a) * mainH * 0.3 });
  });
  const springs: [string, string, number][] = [];
  for (const { e } of strong) if (!isGroup(e)) springs.push([e.source, e.target, 1]);
  for (const h of hubs) for (const m of h.e.members ?? []) springs.push([h.key, m, 1]);
  for (const r of g.relations) if (linked.has(r.source) && linked.has(r.target)) springs.push([r.source, r.target, 0.08]);

  const k = Math.min(Math.sqrt((W * mainH) / n) * 0.62, 84);
  let temp = W / 10;
  for (let it = 0; it < 300; it++) {
    const disp = new Map<string, P>(ids.map((id) => [id, { x: 0, y: 0 }]));
    for (let i = 0; i < n; i++) {
      for (let j = i + 1; j < n; j++) {
        const a = pos.get(ids[i]) as P;
        const b = pos.get(ids[j]) as P;
        let dx = a.x - b.x;
        let dy = a.y - b.y;
        let d = Math.hypot(dx, dy);
        if (d < 0.01) { dx = 0.01 * (i + 1); dy = 0.01 * (j + 1); d = Math.hypot(dx, dy); }
        if (d > 3 * k) continue; // no long-range push: separate components stay near the centre instead of the corners
        const f = (k * k) / d;
        const da = disp.get(ids[i]) as P;
        const db = disp.get(ids[j]) as P;
        da.x += (dx / d) * f; da.y += (dy / d) * f;
        db.x -= (dx / d) * f; db.y -= (dy / d) * f;
      }
    }
    for (const [s, t, w] of springs) {
      const a = pos.get(s);
      const b = pos.get(t);
      if (!a || !b) continue;
      const dx = a.x - b.x;
      const dy = a.y - b.y;
      const d = Math.max(Math.hypot(dx, dy), 0.01);
      const f = ((d * d) / k) * w;
      const da = disp.get(s) as P;
      const db = disp.get(t) as P;
      da.x -= (dx / d) * f; da.y -= (dy / d) * f;
      db.x += (dx / d) * f; db.y += (dy / d) * f;
    }
    for (const id of ids) {
      const p = pos.get(id) as P;
      const dp = disp.get(id) as P;
      dp.x += (cx - p.x) * 0.04; // gravity keeps separate components near the centre
      dp.y += (cy - p.y) * 0.04;
      const d = Math.max(Math.hypot(dp.x, dp.y), 0.01);
      p.x = Math.min(W - 30, Math.max(30, p.x + (dp.x / d) * Math.min(d, temp)));
      p.y = Math.min(mainH - 30, Math.max(22, p.y + (dp.y / d) * Math.min(d, temp)));
    }
    temp *= 0.975;
  }
  return { pos, height, bandTop, isolated: isolated.length };
}

type Sel = { kind: "node"; id: string } | { kind: "edge"; index: number } | null;

function membersText(e: GraphEdge): string {
  const m = e.members ?? [];
  return m.length > 4 ? m.slice(0, 4).join(", ") + " … (" + m.length + ")" : m.join(", ");
}

function View({ runId }: { runId: string }) {
  const { graph, error, loading } = useGraph(runId);
  const [show, setShow] = useState<Record<Status, boolean>>({ established: true, candidate: true, rejected: false, relation: false });
  const [conflictOnly, setConflictOnly] = useState(false);
  const [severity, setSeverity] = useState("");
  const [sel, setSel] = useState<Sel>(null);

  const all = useMemo(() => (graph ? [...graph.edges, ...(graph.groups ?? []), ...graph.relations] : []), [graph]);
  const lay = useMemo(() => (graph ? layout(graph, all) : null), [graph, all]);
  const visible = useMemo(() => {
    return all
      .map((e, index) => ({ e, index }))
      .filter(({ e }) => {
        if (!show[e.status]) return false;
        if (conflictOnly && !e.conflict) return false;
        if (severity && e.severity !== severity) return false;
        return true;
      });
  }, [all, show, conflictOnly, severity]);

  if (loading && !graph) return <Spinner label="Построение графа…" />;
  if (error) return <ErrorBox error={error} />;
  if (!graph || !lay) return null;
  if (graph.nodes.length === 0) return <Empty title="В прогоне нет требований">Граф строится по выделенным требованиям.</Empty>;

  const { pos } = lay;
  const nodeById = new Map(graph.nodes.map((n) => [n.id, n]));
  const hubPos = (e: GraphEdge, index: number): P => {
    const placed = pos.get(hubKey(index));
    if (placed) return placed;
    const ps = (e.members ?? []).map((m) => pos.get(m)).filter((p): p is P => !!p);
    return { x: ps.reduce((s, p) => s + p.x, 0) / Math.max(ps.length, 1), y: ps.reduce((s, p) => s + p.y, 0) / Math.max(ps.length, 1) };
  };
  const pairCount = new Map<string, number>();
  const curve = (e: GraphEdge): string => {
    const a = pos.get(e.source) as P;
    const b = pos.get(e.target) as P;
    const key = [e.source, e.target].sort().join("|");
    const i = pairCount.get(key) ?? 0;
    pairCount.set(key, i + 1);
    const off = i === 0 ? 0 : (i % 2 ? 1 : -1) * Math.ceil(i / 2) * 22;
    const mx = (a.x + b.x) / 2;
    const my = (a.y + b.y) / 2;
    const dx = b.x - a.x;
    const dy = b.y - a.y;
    const d = Math.max(Math.hypot(dx, dy), 1);
    return "M" + a.x + "," + a.y + " Q" + (mx - (dy / d) * off) + "," + (my + (dx / d) * off) + " " + b.x + "," + b.y;
  };
  const spokes = (e: GraphEdge, index: number): string => {
    const h = hubPos(e, index);
    return (e.members ?? []).map((m) => pos.get(m)).filter((p): p is P => !!p).map((p) => "M" + h.x + "," + h.y + " L" + p.x + "," + p.y).join(" ");
  };

  const counts = (s: string) => all.filter((e) => e.status === s).length;
  const selEdge = sel?.kind === "edge" ? all[sel.index] : null;
  const selNode = sel?.kind === "node" ? nodeById.get(sel.id) : null;
  const dash = (e: GraphEdge) => (e.status === "candidate" || e.status === "rejected" ? { strokeDasharray: "6 4" } : undefined);

  const edgeLabel = (e: GraphEdge) =>
    e.status === "relation"
      ? "Пара для сравнения " + e.source + " — " + e.target + ", не дефект"
      : (e.finding_id ?? "") + " · " + (e.title ?? "") + " (" + STATUS_LABEL[e.status] + (isGroup(e) ? ", требований: " + (e.members?.length ?? 0) : "") + ")";

  return (
    <>
      <div className="filters" aria-label="Фильтры графа">
        {(["established", "candidate", "rejected", "relation"] as const).map((s) => (
          <label className="check" key={s}>
            <input type="checkbox" checked={show[s]} onChange={(e) => setShow({ ...show, [s]: e.target.checked })} data-testid={"filter-" + s} />
            <span>{STATUS_LABEL[s]} <span className="muted num">({fmtNum(counts(s))})</span></span>
          </label>
        ))}
        <label className="check">
          <input type="checkbox" checked={conflictOnly} onChange={(e) => setConflictOnly(e.target.checked)} data-testid="filter-conflict" />
          <span>только противоречия и несогласованности</span>
        </label>
        <select aria-label="Серьёзность" value={severity} onChange={(e) => setSeverity(e.target.value)} data-testid="filter-severity">
          <option value="">Серьёзность: любая</option>
          {Object.entries(SEVERITY_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
      </div>
      <div className="graph-layout">
        <div className="graph-box">
          <svg viewBox={"0 0 " + W + " " + lay.height} role="group" aria-label="Граф связей между требованиями" data-testid="conflict-graph" className="graph">
            {lay.bandTop !== null ? (
              <g className="band" aria-hidden="true">
                {lay.bandTop > 0 ? <line x1="12" x2={W - 12} y1={lay.bandTop + 4} y2={lay.bandTop + 4} /> : null}
                <text x="16" y={lay.bandTop + 22}>Требования без связей в замечаниях: {lay.isolated}</text>
              </g>
            ) : null}
            <g>
              {visible.map(({ e, index }) => {
                const picked = sel?.kind === "edge" && sel.index === index;
                const cls = "edge e-" + e.status + (e.conflict ? " conflict" : "") + (picked ? " picked" : "") + (isGroup(e) ? " group" : "");
                const select = () => setSel({ kind: "edge", index });
                if (isGroup(e)) {
                  const h = hubPos(e, index);
                  const d = spokes(e, index);
                  return (
                    <g key={index} className={cls} data-testid="graph-edge" data-status={e.status} data-kind="group"
                      data-finding={e.finding_id ?? ""} onClick={select}>
                      <path d={d} className="hit" />
                      <path d={d} className="line" style={dash(e)} />
                      <g transform={"translate(" + h.x + "," + h.y + ")"} className="hub">
                        <rect x="-7" y="-7" width="14" height="14" transform="rotate(45)" fill={e.severity ? SEV_COLOR[e.severity] : "#7f8ea3"} />
                        <text y="-12" textAnchor="middle" className="hlabel">{e.finding_id}</text>
                      </g>
                    </g>
                  );
                }
                const d = curve(e);
                return (
                  <g key={index} className={cls} data-testid="graph-edge" data-status={e.status} data-kind={e.kind}
                    data-finding={e.finding_id ?? ""} onClick={select}>
                    <path d={d} className="hit" />
                    <path d={d} className="line" style={dash(e)} />
                  </g>
                );
              })}
            </g>
            <g>
              {graph.nodes.map((n) => {
                const p = pos.get(n.id) as P;
                const picked = sel?.kind === "node" && sel.id === n.id;
                return (
                  <g key={n.id} transform={"translate(" + p.x + "," + p.y + ")"} className={"node" + (picked ? " picked" : "")}
                    data-testid={"graph-node-" + n.id} tabIndex={0} role="button"
                    aria-label={n.id + (n.original_id ? " (" + n.original_id + ")" : "") + ": " + n.statement}
                    onClick={() => setSel({ kind: "node", id: n.id })}
                    onKeyDown={(ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); setSel({ kind: "node", id: n.id }); } }}>
                    <title>{n.id + (n.original_id ? " (" + n.original_id + ")" : "") + ": " + n.statement}</title>
                    {n.confirmed > 0 ? <circle r="13" className="ring" /> : null}
                    <circle r="8" fill={n.worst_severity ? SEV_COLOR[n.worst_severity] : "#2c3b4e"} className="dot" />
                    <text y="22" textAnchor="middle" className="nlabel">{n.id}</text>
                  </g>
                );
              })}
            </g>
          </svg>
          <div className="legend" aria-label="Легенда">
            <span><i className="sw line solid" /> подтверждённая связь</span>
            <span><i className="sw line dashed" /> кандидат, не подтверждён</span>
            <span><i className="sw line faint" /> отклонённый кандидат</span>
            <span><i className="sw line thin" /> пара для сравнения</span>
            <span><i className="sw hubsw" /> замечание о группе (3 требования и больше)</span>
            <span><i className="sw ringsw" /> есть подтверждённый дефект</span>
            {Object.entries(SEV_COLOR).map(([k, c]) => <span key={k}><i className="sw dotsw" style={{ background: c }} /> {SEVERITY_LABEL[k as keyof typeof SEVERITY_LABEL]}</span>)}
            <span><i className="sw dotsw" style={{ background: "#2c3b4e" }} /> без дефектов</span>
          </div>
          <details className="small muted">
            <summary>Пояснения к связям (из ответа сервера)</summary>
            <ul className="plain">{Object.entries(graph.legend).map(([k, v]) => <li key={k}><strong>{STATUS_LABEL[k] ?? k}.</strong> {v}</li>)}</ul>
          </details>
        </div>
        <aside className="card side" aria-live="polite" data-testid="graph-panel">
          {!selEdge && !selNode ? <p className="muted">Выберите узел или связь на графе либо в списке ниже.</p> : null}
          {selNode ? <NodePanel node={selNode} /> : null}
          {selEdge ? <EdgePanel edge={selEdge} /> : null}
        </aside>
      </div>
      <h2 className="section-title">Список связей <span className="muted num">({fmtNum(visible.length)})</span></h2>
      {visible.length === 0 ? <Empty title="Нет связей с такими фильтрами">Включите другие типы связей.</Empty> : (
        <div className="table-wrap">
          <table className="data" data-testid="edge-list">
            <thead><tr><th>Статус</th><th>Требования</th><th>Описание</th><th>Серьёзность</th><th></th></tr></thead>
            <tbody>
              {visible.map(({ e, index }) => (
                <tr key={index}>
                  <td className="small">{STATUS_LABEL[e.status]}{isGroup(e) ? <div className="muted">группа</div> : null}</td>
                  <td className="nowrap">{isGroup(e) ? membersText(e) : e.source + " — " + e.target}</td>
                  <td>{e.status === "relation" ? "Основание: " + (e.reasons ?? []).join(", ") : (e.finding_id ?? "") + " · " + (e.title ?? "")}</td>
                  <td>{e.severity ? <SeverityTag value={e.severity} /> : <span className="muted">—</span>}</td>
                  <td><button type="button" className="btn ghost" onClick={() => setSel({ kind: "edge", index })} aria-label={"Подробнее: " + edgeLabel(e)}>Подробнее</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}

function NodePanel({ node }: { node: GraphNode }) {
  return (
    <div>
      <h3>{node.id}{node.original_id ? " · " + node.original_id : ""}</h3>
      <p>{node.statement}</p>
      <dl className="kv">
        <dt>Раздел</dt><dd>{node.section ?? "—"}</dd>
        <dt>Место</dt><dd>{node.location ?? "—"}</dd>
        <dt>Дефектов (с кандидатами)</dt><dd className="num">{fmtNum(node.defects)}</dd>
        <dt>Из них подтверждено</dt><dd className="num">{fmtNum(node.confirmed)}</dd>
        <dt>Вопросов владельцу</dt><dd className="num">{fmtNum(node.questions)}</dd>
        <dt>Худшая серьёзность</dt><dd><SeverityTag value={node.worst_severity} /></dd>
      </dl>
      <a className="btn" href={href("/evidence", { r: node.id })}>Открыть в инспекторе доказательств</a>
    </div>
  );
}

function EdgePanel({ edge }: { edge: GraphEdge }) {
  const rejected = edge.status === "rejected";
  const group = isGroup(edge);
  return (
    <div>
      <h3>{STATUS_LABEL[edge.status]}{group ? " · группа" : ""}</h3>
      {group ? (
        <>
          <p className="muted small">Замечание называет {edge.members?.length} требований. Оно относится к группе целиком и не утверждает связь каждой пары.</p>
          <ul className="plain small">{(edge.members ?? []).map((m) => <li key={m}><a href={href("/evidence", { r: m })}>{m}</a></li>)}</ul>
        </>
      ) : <p><strong>{edge.source}</strong> — <strong>{edge.target}</strong></p>}
      {edge.status === "relation" ? (
        <>
          <p className="muted">Пара, подобранная программой для сравнения, а не дефект.</p>
          <dl className="kv">
            <dt>Основания</dt><dd>{(edge.reasons ?? []).join(", ") || "—"}</dd>
            <dt>Оценка близости</dt><dd className="num">{edge.score === undefined ? "—" : fmtNum(edge.score)}</dd>
          </dl>
        </>
      ) : (
        <>
          <p>{edge.title}</p>
          <div className="badges">
            {edge.assurance ? <AssuranceTag value={edge.assurance} full /> : null}
            <SeverityTag value={edge.severity} />
          </div>
          <dl className="kv">
            <dt>Замечание</dt><dd>{edge.finding_id}</dd>
            <dt>Тип</dt><dd>{FINDING_TYPE_LABEL[edge.finding_type ?? ""] ?? edge.finding_type}</dd>
          </dl>
          {edge.status === "candidate" ? <div className="alert warn small">Кандидат, не подтверждён: смысловая проверка не выполнялась.</div> : null}
          <a className="btn" href={rejected ? href("/evidence", { v: "rejected", f: edge.finding_id ?? "" }) : href("/evidence", { f: edge.finding_id ?? "" })}>
            Открыть в инспекторе доказательств
          </a>
        </>
      )}
    </div>
  );
}

export function Graph() {
  const { currentId } = useWorkspace();
  return (
    <RunScreen title="Граф конфликтов" subtitle="Требования и связи между ними. Узлы и рёбра берутся только из результата прогона.">
      {() => (currentId ? <View runId={currentId} /> : null)}
    </RunScreen>
  );
}
