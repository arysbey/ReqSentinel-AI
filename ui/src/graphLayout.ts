/* Deterministic layouts of the requirement graph (no randomness: the same result always gives the same picture).
   Both views use only the nodes, edges, groups and relations returned by /api/runs/{id}/graph. */
import type { GraphData, GraphEdge } from "./types";

export type EdgeStatus = "established" | "candidate" | "rejected" | "relation";
export type Sel = { kind: "node"; id: string } | { kind: "edge"; index: number } | null;
export interface Indexed { e: GraphEdge; index: number }

export const STATUS_LABEL: Record<string, string> = {
  established: "подтверждённая связь",
  candidate: "кандидат, не подтверждён",
  rejected: "отклонённый кандидат",
  relation: "пара для сравнения, не дефект",
  group: "замечание о группе требований",
};

export const isGroup = (e: GraphEdge): boolean => e.kind === "group" && (e.members?.length ?? 0) > 2;
export const hubKey = (index: number): string => "hub:" + index;
export const findingKey = (index: number): string => "f:" + index;
export const membersOf = (e: GraphEdge): string[] => (isGroup(e) ? e.members ?? [] : [e.source, e.target]);

/** Every edge with a stable index: pairwise findings, then group findings, then comparison pairs. */
export const allEdges = (g: GraphData): GraphEdge[] => [...g.edges, ...(g.groups ?? []), ...g.relations];

/** Requirements and findings connected to one requirement (for highlighting and the side panel). */
export function neighbourhood(all: GraphEdge[], id: string, visible?: Set<number>) {
  const nodes = new Set<string>([id]);
  const edges = new Set<number>();
  all.forEach((e, index) => {
    if (visible && !visible.has(index)) return;
    const m = membersOf(e);
    if (m.includes(id)) {
      edges.add(index);
      for (const x of m) nodes.add(x);
    }
  });
  return { nodes, edges };
}

/* ------------------------------------------------------------------ 2D */

export const W2 = 900;
const MAIN_H = 470; // area for requirements that are linked by findings
const CELL_W = 74; // grid of requirements without findings that link them
const CELL_H = 44;
const BAND_HEAD = 34;

export interface P { x: number; y: number }
export interface Layout2D { pos: Map<string, P>; height: number; bandTop: number | null; isolated: number }

/**
 * Requirements that no finding links are placed in document order in a band below; linked requirements and the hubs
 * of group findings get a Fruchterman-Reingold layout with a fixed start on a circle and a fixed number of iterations.
 * A group finding pulls its members through one hub, not through a clique of pairwise springs.
 */
export function layout2d(g: GraphData, all: GraphEdge[]): Layout2D {
  const W = W2;
  const pos = new Map<string, P>();
  const strong = all.map((e, index) => ({ e, index })).filter(({ e }) => e.status !== "rejected" && e.status !== "relation");
  const linked = new Set<string>();
  for (const { e } of strong) for (const m of membersOf(e)) linked.add(m);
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

/* ------------------------------------------------------------------ 3D */

export interface V3 { x: number; y: number; z: number }
export interface Layout3D { pos: Map<string, V3>; radius: number; linked: Set<string> }

/** Evenly spread points on a sphere (Fibonacci lattice): deterministic, no clustering at the poles. */
function fibonacci(i: number, n: number, r: number): V3 {
  const y = n === 1 ? 0 : 1 - (2 * (i + 0.5)) / n;
  const rad = Math.sqrt(Math.max(0, 1 - y * y));
  const phi = i * Math.PI * (3 - Math.sqrt(5));
  return { x: Math.cos(phi) * rad * r, y: y * r, z: Math.sin(phi) * rad * r };
}

/**
 * 3D constellation: linked requirements and one node per linking finding (the midpoint of a pair or the hub of a group)
 * get a 3D force layout from a fixed Fibonacci start; requirements without links form an outer shell in document order.
 * Rejected candidates are placed between their requirements and do not move anything.
 */
export function layout3d(g: GraphData, all: GraphEdge[]): Layout3D {
  const pos = new Map<string, V3>();
  const strong = all.map((e, index) => ({ e, index })).filter(({ e }) => e.status === "established" || e.status === "candidate");
  const linked = new Set<string>();
  for (const { e } of strong) for (const m of membersOf(e)) linked.add(m);
  const connected = g.nodes.filter((n) => linked.has(n.id)).map((n) => n.id);
  const isolated = g.nodes.filter((n) => !linked.has(n.id)).map((n) => n.id);
  const fnodes = strong.map(({ e, index }) => ({ e, key: isGroup(e) ? hubKey(index) : findingKey(index) }));
  const ids = [...connected, ...fnodes.map((f) => f.key)];
  const n = ids.length;
  const core = Math.max(26, Math.cbrt(Math.max(n, 1)) * 15);
  ids.forEach((id, i) => pos.set(id, fibonacci(i, n, core)));

  const springs: [string, string, number][] = [];
  for (const f of fnodes) for (const m of membersOf(f.e)) springs.push([f.key, m, 1]);
  for (const r of g.relations) if (linked.has(r.source) && linked.has(r.target)) springs.push([r.source, r.target, 0.06]);

  if (n > 1) {
    const k = core * 0.55;
    let temp = core / 3;
    for (let it = 0; it < 220; it++) {
      const disp = new Map<string, V3>(ids.map((id) => [id, { x: 0, y: 0, z: 0 }]));
      for (let i = 0; i < n; i++) {
        for (let j = i + 1; j < n; j++) {
          const a = pos.get(ids[i]) as V3;
          const b = pos.get(ids[j]) as V3;
          let dx = a.x - b.x, dy = a.y - b.y, dz = a.z - b.z;
          let d = Math.hypot(dx, dy, dz);
          if (d < 0.01) { dx = 0.01 * (i + 1); dy = 0.01 * (j + 1); dz = 0.01; d = Math.hypot(dx, dy, dz); }
          if (d > 3 * k) continue;
          const f = (k * k) / d;
          const da = disp.get(ids[i]) as V3;
          const db = disp.get(ids[j]) as V3;
          da.x += (dx / d) * f; da.y += (dy / d) * f; da.z += (dz / d) * f;
          db.x -= (dx / d) * f; db.y -= (dy / d) * f; db.z -= (dz / d) * f;
        }
      }
      for (const [s, t, w] of springs) {
        const a = pos.get(s);
        const b = pos.get(t);
        if (!a || !b) continue;
        const dx = a.x - b.x, dy = a.y - b.y, dz = a.z - b.z;
        const d = Math.max(Math.hypot(dx, dy, dz), 0.01);
        const f = ((d * d) / k) * w;
        const da = disp.get(s) as V3;
        const db = disp.get(t) as V3;
        da.x -= (dx / d) * f; da.y -= (dy / d) * f; da.z -= (dz / d) * f;
        db.x += (dx / d) * f; db.y += (dy / d) * f; db.z += (dz / d) * f;
      }
      for (const id of ids) {
        const p = pos.get(id) as V3;
        const dp = disp.get(id) as V3;
        dp.x -= p.x * 0.05; dp.y -= p.y * 0.05; dp.z -= p.z * 0.05; // gravity towards the centre
        const d = Math.max(Math.hypot(dp.x, dp.y, dp.z), 0.01);
        const step = Math.min(d, temp) / d;
        p.x += dp.x * step; p.y += dp.y * step; p.z += dp.z * step;
      }
      temp *= 0.97;
    }
  }
  let radius = 0;
  for (const id of ids) {
    const p = pos.get(id) as V3;
    radius = Math.max(radius, Math.hypot(p.x, p.y, p.z));
  }
  const shell = Math.max(radius * 1.45, 40);
  isolated.forEach((id, i) => pos.set(id, fibonacci(i, isolated.length, shell)));
  // rejected candidates sit between their requirements; they never pull the layout
  all.forEach((e, index) => {
    if (e.status !== "rejected") return;
    const ps = membersOf(e).map((m) => pos.get(m)).filter((p): p is V3 => !!p);
    if (!ps.length) return;
    const c = ps.reduce((s, p) => ({ x: s.x + p.x / ps.length, y: s.y + p.y / ps.length, z: s.z + p.z / ps.length }), { x: 0, y: 0, z: 0 });
    pos.set(isGroup(e) ? hubKey(index) : findingKey(index), { x: c.x * 0.92, y: c.y * 0.92 + 2, z: c.z * 0.92 });
  });
  return { pos, radius: isolated.length ? shell : Math.max(radius, 20), linked };
}
