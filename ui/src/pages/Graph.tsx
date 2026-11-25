import { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AssuranceTag, Empty, ErrorBoundary, ErrorBox, Icon, Note, RunScreen, SeverityTag, Spinner } from "../components";
import {
  STATUS_LABEL, W2, allEdges, hubKey, isGroup, layout2d, membersOf, neighbourhood, type EdgeStatus, type Layout2D, type P, type Sel,
} from "../graphLayout";
import { ASSURANCE_LABEL, FINDING_TYPE_LABEL, SEVERITY_LABEL, fmtNum } from "../labels";
import { resolveMotion, usePrefs } from "../prefs";
import { href } from "../router";
import { useGraph, useWorkspace } from "../store";
import type { Assurance, GraphData, GraphEdge, GraphNode } from "../types";

const Graph3D = lazy(() => import("./Graph3D"));

const SEV_FILL: Record<string, string> = { critical: "var(--sev-critical)", major: "var(--sev-major)", minor: "var(--sev-minor)", info: "var(--sev-info)" };

/** Returns why WebGL cannot be used here, or null when a context can be created. Nothing is drawn by this check. */
function webglProblem(): string | null {
  try {
    const canvas = document.createElement("canvas");
    const gl = (canvas.getContext("webgl2") ?? canvas.getContext("webgl")) as WebGLRenderingContext | null;
    if (!gl) return "браузер не предоставил контекст WebGL (аппаратное ускорение выключено или не поддерживается)";
    gl.getExtension("WEBGL_lose_context")?.loseContext();
    return null;
  } catch (error) {
    return "WebGL недоступен: " + (error instanceof Error ? error.message : String(error));
  }
}

function membersText(e: GraphEdge): string {
  const m = e.members ?? [];
  return m.length > 4 ? m.slice(0, 4).join(", ") + " … (" + m.length + ")" : m.join(", ");
}

/* ------------------------------------------------------------------ 2D view */

function Graph2D({ graph, visible, lay, sel, onSelect, keep }: {
  graph: GraphData; visible: { e: GraphEdge; index: number }[]; lay: Layout2D; sel: Sel; onSelect: (s: Sel) => void;
  keep: { nodes: Set<string>; edges: Set<number> } | null;
}) {
  const { pos } = lay;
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
  const dash = (e: GraphEdge) => (e.status === "candidate" || e.status === "rejected" ? { strokeDasharray: "6 4" } : undefined);
  return (
    <svg viewBox={"0 0 " + W2 + " " + lay.height} role="group" aria-label="Граф связей между требованиями" data-testid="conflict-graph" className={"graph" + (keep ? " focused" : "")}>
      {lay.bandTop !== null ? (
        <g className="band" aria-hidden="true">
          {lay.bandTop > 0 ? <line x1="12" x2={W2 - 12} y1={lay.bandTop + 4} y2={lay.bandTop + 4} /> : null}
          <text x="16" y={lay.bandTop + 22}>Требования без связей в замечаниях: {lay.isolated}</text>
        </g>
      ) : null}
      <g>
        {visible.map(({ e, index }) => {
          const picked = sel?.kind === "edge" && sel.index === index;
          const dim = keep && !keep.edges.has(index) ? " dim" : "";
          const cls = "edge e-" + e.status + (e.conflict ? " conflict" : "") + (picked ? " picked" : "") + (isGroup(e) ? " group" : "") + dim;
          const select = () => onSelect({ kind: "edge", index });
          if (isGroup(e)) {
            const h = hubPos(e, index);
            const d = spokes(e, index);
            return (
              <g key={index} className={cls} data-testid="graph-edge" data-status={e.status} data-kind="group" data-finding={e.finding_id ?? ""} onClick={select}>
                <path d={d} className="hit" />
                <path d={d} className="line" style={dash(e)} />
                <g transform={"translate(" + h.x + "," + h.y + ")"} className="hub">
                  <rect x="-7" y="-7" width="14" height="14" transform="rotate(45)" style={{ fill: e.severity ? SEV_FILL[e.severity] : "var(--sev-info)" }} />
                  <text y="-12" textAnchor="middle" className="hlabel">{e.finding_id}</text>
                </g>
              </g>
            );
          }
          const d = curve(e);
          return (
            <g key={index} className={cls} data-testid="graph-edge" data-status={e.status} data-kind={e.kind} data-finding={e.finding_id ?? ""} onClick={select}>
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
          const dim = keep && !keep.nodes.has(n.id) ? " dim" : "";
          return (
            <g key={n.id} transform={"translate(" + p.x + "," + p.y + ")"} className={"node" + (picked ? " picked" : "") + dim}
              data-testid={"graph-node-" + n.id} tabIndex={0} role="button" aria-pressed={picked}
              aria-label={n.id + (n.original_id ? " (" + n.original_id + ")" : "") + ": " + n.statement}
              onClick={() => onSelect({ kind: "node", id: n.id })}
              onKeyDown={(ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); onSelect({ kind: "node", id: n.id }); } }}>
              <title>{n.id + (n.original_id ? " (" + n.original_id + ")" : "") + ": " + n.statement}</title>
              {n.confirmed > 0 ? <circle r="13" className="ring" /> : null}
              <circle r="8" style={{ fill: n.worst_severity ? SEV_FILL[n.worst_severity] : "var(--graph-node)" }} className="dot" />
              <text y="22" textAnchor="middle" className="nlabel">{n.id}</text>
            </g>
          );
        })}
      </g>
    </svg>
  );
}

function Legend({ mode }: { mode: "2d" | "3d" }) {
  return (
    <div className="legend" aria-label="Легенда">
      {mode === "3d" ? (
        <>
          <span><i className="sw dotsw" style={{ background: "var(--text-3)" }} /> шар — требование (цвет — худшая серьёзность)</span>
          <span><i className="sw hubsw" style={{ background: "var(--ok)" }} /> сплошной ромб — подтверждённое замечание</span>
          <span><i className="sw hubsw hollow" /> контурный ромб — кандидат, не подтверждён</span>
          <span><i className="sw hubsw big" /> крупный ромб — замечание о группе</span>
          <span><i className="sw ringsw" /> ореол — есть подтверждённый дефект</span>
          <span><i className="sw line thin" /> тонкая серая — пара для сравнения</span>
        </>
      ) : (
        <>
          <span><i className="sw line solid" /> подтверждённая связь</span>
          <span><i className="sw line dashed" /> кандидат, не подтверждён</span>
          <span><i className="sw line faint" /> отклонённый кандидат</span>
          <span><i className="sw line thin" /> пара для сравнения</span>
          <span><i className="sw hubsw" /> замечание о группе (3 требования и больше)</span>
          <span><i className="sw ringsw" /> есть подтверждённый дефект</span>
        </>
      )}
      {Object.entries(SEV_FILL).map(([k, c]) => <span key={k}><i className="sw dotsw" style={{ background: c }} /> {SEVERITY_LABEL[k as keyof typeof SEVERITY_LABEL]}</span>)}
      <span><i className="sw dotsw" style={{ background: "var(--graph-node)" }} /> без дефектов</span>
    </div>
  );
}

/* ------------------------------------------------------------------ page */

function View({ runId }: { runId: string }) {
  const { graph, error, loading } = useGraph(runId);
  const { prefs, set, theme } = usePrefs();
  const [show, setShow] = useState<Record<EdgeStatus, boolean>>({ established: true, candidate: true, rejected: false, relation: false });
  const [conflictOnly, setConflictOnly] = useState(false);
  const [severity, setSeverity] = useState("");
  const [assurance, setAssurance] = useState<"" | Assurance>("");
  const [sel, setSel] = useState<Sel>(null);
  const [query, setQuery] = useState("");
  const [miss, setMiss] = useState("");
  const [lost, setLost] = useState<string | null>(null);
  const [fs, setFs] = useState<"" | "native" | "css">("");
  const [resetTick, setResetTick] = useState(0);
  const stage = useRef<HTMLDivElement>(null);
  const wanted = prefs.graphMode;
  const detected = useMemo(() => (wanted === "3d" ? webglProblem() : null), [wanted]);
  const problem = lost ?? detected;
  const mode: "2d" | "3d" = wanted === "3d" && !problem ? "3d" : "2d";
  const reduced = resolveMotion(prefs.motion) === "reduced"; // from the preference itself, so a change applies at once

  const all = useMemo(() => (graph ? allEdges(graph) : []), [graph]);
  const lay = useMemo(() => (graph ? layout2d(graph, all) : null), [graph, all]);
  const visible = useMemo(() => all.map((e, index) => ({ e, index })).filter(({ e }) => {
    if (!show[e.status]) return false;
    if (conflictOnly && !e.conflict) return false;
    if (severity && e.severity !== severity) return false;
    if (assurance && e.assurance !== assurance) return false;
    return true;
  }), [all, show, conflictOnly, severity, assurance]);
  const visibleSet = useMemo(() => new Set(visible.map((v) => v.index)), [visible]);
  const keep = useMemo(() => {
    if (sel?.kind === "node") return neighbourhood(all, sel.id, visibleSet);
    if (sel?.kind === "edge" && all[sel.index]) return { nodes: new Set(membersOf(all[sel.index])), edges: new Set([sel.index]) };
    return null;
  }, [sel, all, visibleSet]);

  useEffect(() => {
    const on = () => setFs((v) => (document.fullscreenElement === stage.current ? "native" : v === "native" ? "" : v));
    document.addEventListener("fullscreenchange", on);
    return () => document.removeEventListener("fullscreenchange", on);
  }, []);
  useEffect(() => {
    if (fs !== "css") return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setFs(""); };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [fs]);
  const toggleFs = async () => {
    if (fs === "native") { await document.exitFullscreen().catch(() => undefined); setFs(""); return; }
    if (fs === "css") { setFs(""); return; }
    try {
      if (!stage.current?.requestFullscreen) throw new Error("no fullscreen api");
      await stage.current.requestFullscreen();
      setFs("native");
    } catch {
      setFs("css"); // the page fills the window instead
    }
  };
  const onUnavailable = useCallback((reason: string) => setLost(reason), []);

  if (loading && !graph) return <Spinner label="Построение графа…" />;
  if (error) return <ErrorBox error={error} />;
  if (!graph || !lay) return null;
  if (graph.nodes.length === 0) return <Empty title="В прогоне нет требований">Граф строится по выделенным требованиям.</Empty>;

  const nodeById = new Map(graph.nodes.map((n) => [n.id, n]));
  const counts = (s: string) => all.filter((e) => e.status === s).length;
  const selEdge = sel?.kind === "edge" ? all[sel.index] : null;
  const selNode = sel?.kind === "node" ? nodeById.get(sel.id) : null;
  const edgeLabel = (e: GraphEdge) =>
    e.status === "relation" ? "Пара для сравнения " + e.source + " — " + e.target + ", не дефект"
      : (e.finding_id ?? "") + " · " + (e.title ?? "") + " (" + STATUS_LABEL[e.status] + (isGroup(e) ? ", требований: " + (e.members?.length ?? 0) : "") + ")";

  const find = () => {
    const q = query.trim().toLowerCase();
    if (!q) return;
    const hit = graph.nodes.find((n) => n.id.toLowerCase() === q || (n.original_id ?? "").toLowerCase() === q)
      ?? graph.nodes.find((n) => n.id.toLowerCase().startsWith(q) || (n.original_id ?? "").toLowerCase().startsWith(q));
    if (!hit) { setMiss(`Требование «${query.trim()}» не найдено в этом прогоне`); return; }
    setMiss("");
    setSel({ kind: "node", id: hit.id });
    if (mode === "2d") document.querySelector('[data-testid="graph-node-' + CSS.escape(hit.id) + '"]')?.scrollIntoView({ block: "nearest" });
  };
  const linkedNodes = graph.nodes.filter((n) => all.some((e, i) => visibleSet.has(i) && membersOf(e).includes(n.id)));

  return (
    <>
      <div className={"graph-stage" + (fs === "css" ? " fs" : "")} ref={stage} data-tour="graph" data-testid="graph-stage">
        <div className="graph-toolbar">
          <div className="seg small" role="radiogroup" aria-label="Режим графа">
            <button type="button" role="radio" aria-checked={wanted === "2d"} className={wanted === "2d" ? "on" : ""} onClick={() => { setLost(null); set("graphMode", "2d"); }} data-testid="graph-mode-2d">
              <Icon name="square" size={15} />2D-схема
            </button>
            <button type="button" role="radio" aria-checked={wanted === "3d"} className={wanted === "3d" ? "on" : ""} onClick={() => { setLost(null); set("graphMode", "3d"); }} data-testid="graph-mode-3d">
              <Icon name="box" size={15} />3D-созвездие
            </button>
          </div>
          <form className="graph-search" role="search" onSubmit={(e) => { e.preventDefault(); find(); }}>
            <input type="search" list="graph-ids" placeholder="Номер, например REQ-012" aria-label="Найти требование по номеру" value={query}
              onChange={(e) => { setQuery(e.target.value); setMiss(""); }} data-testid="graph-search" />
            <datalist id="graph-ids">{graph.nodes.map((n) => <option key={n.id} value={n.id}>{n.original_id ?? ""}</option>)}</datalist>
            <button type="submit" className="btn sm" data-testid="graph-search-go"><Icon name="target" size={15} />Найти</button>
          </form>
          <span className="spacer" />
          {sel ? <button type="button" className="btn ghost sm" onClick={() => setSel(null)} data-testid="graph-clear"><Icon name="close" size={15} />Снять выбор</button> : null}
          {mode === "3d" ? <button type="button" className="btn sm" onClick={() => setResetTick((n) => n + 1)} data-testid="g3d-reset"><Icon name="reset" size={15} />Исходный вид</button> : null}
          <button type="button" className="btn sm" aria-pressed={fs !== ""} onClick={toggleFs} data-testid="graph-fullscreen">
            <Icon name={fs ? "shrink" : "expand"} size={15} />{fs ? "Выйти из полноэкранного" : "На весь экран"}
          </button>
        </div>
        {miss ? <p className="small warnline" role="status" data-testid="graph-search-miss">{miss}</p> : null}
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
          <select aria-label="Доказанность" value={assurance} onChange={(e) => setAssurance(e.target.value as "" | Assurance)} data-testid="filter-graph-assurance">
            <option value="">Доказанность: любая</option>
            {(Object.keys(ASSURANCE_LABEL) as Assurance[]).map((a) => <option key={a} value={a}>{ASSURANCE_LABEL[a]}</option>)}
          </select>
        </div>
        {wanted === "3d" && problem ? (
          <Note tone="info" testId="webgl-fallback">
            <strong>3D-режим недоступен в этом браузере, показана 2D-схема.</strong> Причина: {problem}. Данные те же; переключиться обратно можно кнопкой «2D-схема».
          </Note>
        ) : null}
        <div className="graph-layout">
          <div className="graph-box">
            {mode === "3d" ? (
              <ErrorBoundary resetKey={runId} fallback={(e) => <Note tone="crit" testId="g3d-error">3D-визуализация остановлена: {e.message}. Выберите 2D-схему — анализ это не затрагивает.</Note>}>
                <Suspense fallback={<div className="g3d-wrap g3d-loading"><Spinner label="Загрузка 3D-модуля…" shape="line" /></div>}>
                  <Graph3D graph={graph} all={all} visible={visibleSet} sel={sel} onSelect={setSel} resetTick={resetTick} reduced={reduced} theme={theme} onUnavailable={onUnavailable} />
                </Suspense>
              </ErrorBoundary>
            ) : (
              <Graph2D graph={graph} visible={visible} lay={lay} sel={sel} onSelect={setSel} keep={keep} />
            )}
            <Legend mode={mode} />
            {mode === "3d" ? (
              <details className="small">
                <summary>Узлы со связями — выбор с клавиатуры ({linkedNodes.length})</summary>
                <div className="g3d-list" role="list">
                  {linkedNodes.map((n) => (
                    <button key={n.id} type="button" role="listitem" aria-pressed={sel?.kind === "node" && sel.id === n.id} onClick={() => setSel({ kind: "node", id: n.id })} data-testid={"g3d-pick-" + n.id}>
                      <span className="mono strong">{n.id}</span><span className="muted">{n.statement.slice(0, 80)}</span>
                    </button>
                  ))}
                </div>
              </details>
            ) : null}
            <details className="small muted">
              <summary>Пояснения к связям (из ответа сервера)</summary>
              <ul className="plain">{Object.entries(graph.legend).map(([k, v]) => <li key={k}><strong>{STATUS_LABEL[k] ?? k}.</strong> {v}</li>)}</ul>
            </details>
          </div>
          <aside className="card side" aria-live="polite" data-testid="graph-panel">
            {!selEdge && !selNode ? <p className="muted">Выберите узел или связь на графе, найдите требование по номеру или выберите строку в списке ниже.</p> : null}
            {selNode ? <NodePanel node={selNode} all={all} visible={visibleSet} onPick={(index) => setSel({ kind: "edge", index })} /> : null}
            {selEdge ? <EdgePanel edge={selEdge} onPickNode={(id) => setSel({ kind: "node", id })} /> : null}
          </aside>
        </div>
      </div>
      <h2 className="section-title">Список связей <span className="muted num">({fmtNum(visible.length)})</span></h2>
      {visible.length === 0 ? <Empty title="Нет связей с такими фильтрами">Включите другие типы связей.</Empty> : (
        <div className="table-wrap">
          <table className="data" data-testid="edge-list">
            <thead><tr><th scope="col">Статус</th><th scope="col">Требования</th><th scope="col">Описание</th><th scope="col">Серьёзность</th><th scope="col"><span className="sr">Действие</span></th></tr></thead>
            <tbody>
              {visible.map(({ e, index }) => (
                <tr key={index} className={sel?.kind === "edge" && sel.index === index ? "picked-row" : ""}>
                  <td className="small">{STATUS_LABEL[e.status]}{isGroup(e) ? <div className="muted">группа</div> : null}</td>
                  <td className="nowrap">{isGroup(e) ? membersText(e) : e.source + " — " + e.target}</td>
                  <td>{e.status === "relation" ? "Основание: " + (e.reasons ?? []).join(", ") : (e.finding_id ?? "") + " · " + (e.title ?? "")}</td>
                  <td>{e.severity ? <SeverityTag value={e.severity} /> : <span className="muted">—</span>}</td>
                  <td><button type="button" className="btn ghost sm" onClick={() => setSel({ kind: "edge", index })} aria-label={"Подробнее: " + edgeLabel(e)}>Подробнее</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}

function NodePanel({ node, all, visible, onPick }: { node: GraphNode; all: GraphEdge[]; visible: Set<number>; onPick: (index: number) => void }) {
  const touching = all.map((e, index) => ({ e, index })).filter(({ e, index }) => visible.has(index) && e.status !== "relation" && membersOf(e).includes(node.id));
  return (
    <div>
      <div className="overline">Требование</div>
      <h2 style={{ margin: "4px 0 8px" }}>{node.id}{node.original_id ? " · " + node.original_id : ""}</h2>
      <p>{node.statement}</p>
      <dl className="kv small">
        <dt>Раздел</dt><dd>{node.section ?? "—"}</dd>
        <dt>Место</dt><dd>{node.location ?? "—"}</dd>
        <dt>Дефектов (с кандидатами)</dt><dd className="num">{fmtNum(node.defects)}</dd>
        <dt>Из них подтверждено</dt><dd className="num">{fmtNum(node.confirmed)}</dd>
        <dt>Вопросов владельцу</dt><dd className="num">{fmtNum(node.questions)}</dd>
        <dt>Худшая серьёзность</dt><dd><SeverityTag value={node.worst_severity} /></dd>
      </dl>
      {touching.length ? (
        <>
          <h3>Связи на графе · {touching.length}</h3>
          <ul className="bare rel-list">
            {touching.map(({ e, index }) => (
              <li key={index}>
                <button type="button" className="linklike" onClick={() => onPick(index)}>{e.finding_id} · {e.title}</button>
                {e.assurance ? <AssuranceTag value={e.assurance} /> : null}
              </li>
            ))}
          </ul>
        </>
      ) : <p className="muted small">На графе с текущими фильтрами связей нет.</p>}
      <div className="actions">
        <a className="btn primary sm" href={href("/evidence", { r: node.id })}><Icon name="search" size={15} />В инспекторе доказательств</a>
        <a className="btn sm" href={href("/requirements", { r: node.id })} data-testid="graph-to-requirement"><Icon name="list" size={15} />Карточка требования</a>
      </div>
    </div>
  );
}

function EdgePanel({ edge, onPickNode }: { edge: GraphEdge; onPickNode: (id: string) => void }) {
  const rejected = edge.status === "rejected";
  const group = isGroup(edge);
  return (
    <div>
      <div className="overline">{STATUS_LABEL[edge.status]}{group ? " · группа" : ""}</div>
      {group ? (
        <>
          <p className="muted small">Замечание называет {edge.members?.length} требований. Оно относится к группе целиком и не утверждает связь каждой пары.</p>
          <div className="chips">{(edge.members ?? []).map((m) => <button type="button" key={m} className="chip" onClick={() => onPickNode(m)}>{m}</button>)}</div>
        </>
      ) : (
        <div className="chips" style={{ margin: "6px 0" }}>
          <button type="button" className="chip" onClick={() => onPickNode(edge.source)}>{edge.source}</button>
          <span className="muted">—</span>
          <button type="button" className="chip" onClick={() => onPickNode(edge.target)}>{edge.target}</button>
        </div>
      )}
      {edge.status === "relation" ? (
        <>
          <p className="muted">Пара, подобранная программой для сравнения, а не дефект.</p>
          <dl className="kv small">
            <dt>Основания</dt><dd>{(edge.reasons ?? []).join(", ") || "—"}</dd>
            <dt>Оценка близости</dt><dd className="num">{edge.score === undefined ? "—" : fmtNum(edge.score)}</dd>
          </dl>
        </>
      ) : (
        <>
          <h2 style={{ margin: "8px 0" }}>{edge.title}</h2>
          <div className="badges">
            {edge.assurance ? <AssuranceTag value={edge.assurance} full /> : null}
            <SeverityTag value={edge.severity} />
          </div>
          <dl className="kv small" style={{ marginTop: 10 }}>
            <dt>Замечание</dt><dd>{edge.finding_id}</dd>
            <dt>Тип</dt><dd>{FINDING_TYPE_LABEL[edge.finding_type ?? ""] ?? edge.finding_type}</dd>
          </dl>
          {edge.status === "candidate" ? <div className="assure warn"><Icon name="candidate" /><div>Кандидат, не подтверждён: семантическая проверка его не подтвердила.</div></div> : null}
          <div className="actions">
            <a className="btn primary sm" href={rejected ? href("/evidence", { v: "rejected", f: edge.finding_id ?? "" }) : href("/evidence", { f: edge.finding_id ?? "" })} data-testid="graph-to-evidence">
              <Icon name="search" size={15} />Открыть доказательства
            </a>
          </div>
        </>
      )}
    </div>
  );
}

export function Graph() {
  const { currentId } = useWorkspace();
  return (
    <RunScreen title="Граф конфликтов" subtitle="Требования и связи между ними: плоская схема или 3D-созвездие. Узлы и связи берутся только из результата прогона.">
      {() => (currentId ? <View runId={currentId} /> : null)}
    </RunScreen>
  );
}
