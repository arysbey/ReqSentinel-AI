/* 3D requirements constellation (three.js, loaded lazily). It draws only the graph returned by the server:
   requirement nodes, one node per linking finding, group hubs and comparison pairs. Rendering happens on demand:
   a frame is drawn only while the camera moves, a transition runs or the data changes, never in an idle loop. */
import { useEffect, useRef, type KeyboardEvent } from "react";
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { findingKey, hubKey, isGroup, layout3d, membersOf, neighbourhood, type Sel, type V3 } from "../graphLayout";
import type { GraphData, GraphEdge, GraphNode } from "../types";

export interface Graph3DProps {
  graph: GraphData; all: GraphEdge[]; visible: Set<number>; sel: Sel; onSelect: (s: Sel) => void;
  resetTick: number; reduced: boolean; theme: string; onUnavailable: (reason: string) => void;
}

type Pick = { kind: "node"; id: string } | { kind: "edge"; index: number };

function cssColor(name: string, fallback: string): THREE.Color {
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return new THREE.Color(/^#[0-9a-f]{3,8}$/i.test(v) ? v.slice(0, 7) : fallback);
}

function palette() {
  return {
    critical: cssColor("--sev-critical", "#e5706b"), major: cssColor("--sev-major", "#e6ad4e"), minor: cssColor("--sev-minor", "#5db3d6"),
    info: cssColor("--sev-info", "#8a97a8"), none: cssColor("--graph-node", "#2e3e52"), ok: cssColor("--ok", "#45c98f"),
    warn: cssColor("--warn", "#e6ad4e"), rejected: cssColor("--graph-rejected", "#6b7b8f"), rel: cssColor("--graph-rel", "#5d6e84"),
    pick: cssColor("--accent-2", "#45c2dc"), accent: cssColor("--accent", "#4cc4b8"),
  };
}
type Palette = ReturnType<typeof palette>;

interface NodeObj { key: string; mesh: THREE.Mesh; halo?: THREE.Mesh; label?: HTMLDivElement; pick: Pick; base: THREE.Color; role: string; linked: boolean }
interface LineObj { index: number; line: THREE.Line; base: THREE.Color; role: string; baseOpacity: number }

class Constellation {
  private renderer: THREE.WebGLRenderer;
  private scene = new THREE.Scene();
  private camera: THREE.PerspectiveCamera;
  private controls: OrbitControls;
  private raycaster = new THREE.Raycaster();
  private nodes = new Map<string, NodeObj>();
  private lines: LineObj[] = [];
  private raf = 0;
  private frames = 0;
  private disposed = false;
  private tween: { t0: number; dur: number; fromT: THREE.Vector3; toT: THREE.Vector3; fromP: THREE.Vector3; toP: THREE.Vector3 } | null = null;
  private hovered: string | null = null;
  private sel: Sel = null;
  private visible = new Set<number>();
  private home: { target: THREE.Vector3; pos: THREE.Vector3 };
  private ro: ResizeObserver;
  private down: { x: number; y: number } | null = null;
  private colors: Palette;
  private radius: number;
  reduced = false;

  constructor(private wrap: HTMLDivElement, private host: HTMLDivElement, private labelHost: HTMLDivElement, private statsEl: HTMLDivElement,
    private graph: GraphData, private all: GraphEdge[], private onSelect: (s: Sel) => void, private onLost: (reason: string) => void) {
    this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: "low-power" });
    let controls: OrbitControls | undefined;
    try {
      this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
      this.renderer.domElement.setAttribute("aria-hidden", "true");
      host.appendChild(this.renderer.domElement);
      this.colors = palette();
      const lay = layout3d(graph, all);
      this.radius = lay.radius;
      this.camera = new THREE.PerspectiveCamera(48, 1, 0.5, lay.radius * 20);
      this.home = { target: new THREE.Vector3(0, 0, 0), pos: new THREE.Vector3(lay.radius * 0.35, lay.radius * 0.45, lay.radius * 2.35) };
      this.camera.position.copy(this.home.pos);
      this.controls = controls = new OrbitControls(this.camera, this.renderer.domElement);
      this.controls.enableDamping = true;
      this.controls.dampingFactor = 0.09;
      this.controls.screenSpacePanning = true;
      this.controls.minDistance = 6;
      this.controls.maxDistance = lay.radius * 7;
      this.controls.addEventListener("change", this.requestRender);

      this.scene.add(new THREE.HemisphereLight(0xffffff, 0x223344, 1.5));
      const sun = new THREE.DirectionalLight(0xffffff, 1.6);
      sun.position.set(40, 70, 60);
      this.scene.add(sun);
      this.build(lay.pos, lay.linked);

      this.ro = new ResizeObserver(() => this.resize());
      this.ro.observe(wrap);
      this.resize();
    } catch (error) {
      // A half-built scene must not keep the WebGL context, the canvas or the labels: the 2D view takes over.
      controls?.dispose();
      this.releaseScene();
      throw error;
    }
    const el = this.renderer.domElement;
    el.addEventListener("pointerdown", this.onDown);
    el.addEventListener("pointerup", this.onUp);
    el.addEventListener("pointermove", this.onMove);
    el.addEventListener("pointerleave", this.onLeave);
    el.addEventListener("webglcontextlost", this.onContextLost);
    document.addEventListener("visibilitychange", this.onVisibility);
  }

  /* ---------------------------------------------------------------- scene */

  private label(text: string, cls: string): HTMLDivElement {
    const d = document.createElement("div");
    d.className = "g3d-label " + cls;
    d.textContent = text;
    d.style.display = "none";
    this.labelHost.appendChild(d);
    return d;
  }

  private build(pos: Map<string, V3>, linked: Set<string>) {
    const c = this.colors;
    const role = (s: string | null | undefined) => (s && s in c ? s : "none");
    const reqGeo = new THREE.SphereGeometry(2.2, 20, 14);
    const smallGeo = new THREE.SphereGeometry(1.25, 12, 8);
    const haloGeo = new THREE.SphereGeometry(3.7, 20, 14);
    const pairGeo = new THREE.OctahedronGeometry(1.5);
    const hubGeo = new THREE.OctahedronGeometry(2.4);
    const at = (key: string) => {
      const p = pos.get(key);
      return p ? new THREE.Vector3(p.x, p.y, p.z) : null;
    };

    for (const n of this.graph.nodes as GraphNode[]) {
      const p = at(n.id);
      if (!p) continue;
      const isLinked = linked.has(n.id);
      const nodeRole = isLinked ? role(n.worst_severity) : "none";
      const base = this.color(nodeRole).clone();
      const mat = new THREE.MeshStandardMaterial({ color: base, emissive: base, emissiveIntensity: isLinked ? 0.35 : 0.15, roughness: 0.45, metalness: 0.08, transparent: true });
      const mesh = new THREE.Mesh(isLinked ? reqGeo : smallGeo, mat);
      mesh.position.copy(p);
      mesh.userData.key = n.id;
      this.scene.add(mesh);
      let halo: THREE.Mesh | undefined;
      if (n.confirmed > 0) {
        halo = new THREE.Mesh(haloGeo, new THREE.MeshBasicMaterial({ color: c.ok, transparent: true, opacity: 0.16, depthWrite: false }));
        halo.position.copy(p);
        this.scene.add(halo);
      }
      this.nodes.set(n.id, { key: n.id, mesh, halo, base, role: nodeRole, pick: { kind: "node", id: n.id }, linked: isLinked,
        label: this.label(n.id, isLinked ? "req" : "req iso") });
    }

    this.all.forEach((e, index) => {
      if (e.status === "relation") {
        const a = at(e.source);
        const b = at(e.target);
        if (!a || !b) return;
        const line = new THREE.Line(new THREE.BufferGeometry().setFromPoints([a, b]), new THREE.LineBasicMaterial({ color: c.rel, transparent: true, opacity: 0.35 }));
        this.scene.add(line);
        this.lines.push({ index, line, base: c.rel.clone(), role: "rel", baseOpacity: 0.35 });
        return;
      }
      const key = isGroup(e) ? hubKey(index) : findingKey(index);
      const p = at(key);
      if (!p) return;
      const fRole = e.status === "rejected" ? "rejected" : role(e.severity);
      const color = this.color(fRole);
      const mat = e.status === "established"
        ? new THREE.MeshStandardMaterial({ color, emissive: color, emissiveIntensity: 0.45, roughness: 0.35, transparent: true })
        : new THREE.MeshBasicMaterial({ color, wireframe: true, transparent: true, opacity: e.status === "rejected" ? 0.5 : 1 });
      const mesh = new THREE.Mesh(isGroup(e) ? hubGeo : pairGeo, mat);
      mesh.position.copy(p);
      mesh.userData.key = key;
      this.scene.add(mesh);
      this.nodes.set(key, { key, mesh, base: color.clone(), role: fRole, pick: { kind: "edge", index }, linked: true,
        label: this.label(e.finding_id ?? "", "fnd" + (isGroup(e) ? " hub" : "")) });
      const lineRole = e.status === "established" ? "ok" : e.status === "candidate" ? "warn" : "rejected";
      const lineColor = this.color(lineRole);
      const opacity = e.status === "rejected" ? 0.4 : e.status === "candidate" ? 0.8 : 0.9;
      for (const m of membersOf(e)) {
        const q = at(m);
        if (!q) continue;
        const geo = new THREE.BufferGeometry().setFromPoints([p, q]);
        const lmat = e.status === "established"
          ? new THREE.LineBasicMaterial({ color: lineColor, transparent: true, opacity })
          : new THREE.LineDashedMaterial({ color: lineColor, dashSize: 1.6, gapSize: 1.1, transparent: true, opacity });
        const line = new THREE.Line(geo, lmat);
        if (e.status !== "established") line.computeLineDistances();
        this.scene.add(line);
        this.lines.push({ index, line, base: lineColor.clone(), role: lineRole, baseOpacity: opacity });
      }
    });
    this.wrap.dataset.requirements = String(this.graph.nodes.length);
    this.wrap.dataset.findings = String([...this.nodes.values()].filter((n) => n.pick.kind === "edge").length);
  }

  /* ---------------------------------------------------------------- state from React */

  setVisible(visible: Set<number>) {
    this.visible = visible;
    for (const n of this.nodes.values()) if (n.pick.kind === "edge") n.mesh.visible = visible.has(n.pick.index);
    for (const l of this.lines) l.line.visible = visible.has(l.index);
    this.paint();
  }

  setSelection(sel: Sel, focus: boolean) {
    this.sel = sel;
    this.wrap.dataset.selected = sel ? (sel.kind === "node" ? sel.id : "edge:" + sel.index) : "";
    this.paint();
    if (focus && sel) {
      const key = sel.kind === "node" ? sel.id : (isGroup(this.all[sel.index]) ? hubKey(sel.index) : findingKey(sel.index));
      const n = this.nodes.get(key);
      if (n) this.focusOn(n.mesh.position);
    }
  }

  private color(role: string): THREE.Color {
    return (this.colors as Record<string, THREE.Color>)[role] ?? this.colors.none;
  }

  /** Theme switch: the same roles get the colours of the new theme. */
  setTheme() {
    this.colors = palette();
    for (const n of this.nodes.values()) {
      n.base.copy(this.color(n.role));
      if (n.halo) (n.halo.material as THREE.MeshBasicMaterial).color.copy(this.colors.ok);
    }
    for (const l of this.lines) l.base.copy(this.color(l.role));
    this.paint();
  }

  reset() {
    this.animateTo(this.home.target, this.home.pos);
  }

  /** Highlight the neighbourhood of the selection, dim the rest; colours never change meaning. */
  private paint() {
    const sel = this.sel;
    let keep: { nodes: Set<string>; edges: Set<number> } | null = null;
    if (sel?.kind === "node") keep = neighbourhood(this.all, sel.id, this.visible);
    else if (sel?.kind === "edge") keep = { nodes: new Set(membersOf(this.all[sel.index])), edges: new Set([sel.index]) };
    for (const n of this.nodes.values()) {
      const on = !keep || (n.pick.kind === "node" ? keep.nodes.has(n.key) : keep.edges.has(n.pick.index));
      const picked = sel && ((sel.kind === "node" && n.pick.kind === "node" && sel.id === n.key) || (sel.kind === "edge" && n.pick.kind === "edge" && sel.index === n.pick.index));
      const mat = n.mesh.material as THREE.MeshStandardMaterial | THREE.MeshBasicMaterial;
      mat.color.copy(picked ? this.colors.pick : n.base);
      if ("emissive" in mat) mat.emissive.copy(picked ? this.colors.pick : n.base);
      mat.opacity = on ? (n.pick.kind === "edge" && this.all[n.pick.index].status === "rejected" ? 0.5 : 1) : 0.12;
      n.mesh.scale.setScalar(picked ? 1.45 : n.key === this.hovered ? 1.2 : 1);
      if (n.halo) (n.halo.material as THREE.MeshBasicMaterial).opacity = on ? 0.16 : 0.03;
      if (n.label) {
        n.label.classList.toggle("on", Boolean(picked));
        let show: boolean;
        if (n.key === this.hovered || picked) show = true;
        else if (keep) show = on && n.mesh.visible;
        else show = n.pick.kind === "node" ? n.linked : isGroup(this.all[n.pick.index]) && n.mesh.visible;
        n.label.dataset.show = String(show);
      }
    }
    for (const l of this.lines) {
      const on = !keep || keep.edges.has(l.index);
      const mat = l.line.material as THREE.LineBasicMaterial;
      const picked = sel?.kind === "edge" && sel.index === l.index;
      mat.color.copy(picked ? this.colors.pick : l.base);
      mat.opacity = on ? (picked ? 1 : l.baseOpacity) : 0.05;
    }
    this.requestRender();
  }

  /* ---------------------------------------------------------------- camera */

  private focusOn(p: THREE.Vector3) {
    const dir = this.camera.position.clone().sub(this.controls.target).normalize();
    const dist = Math.min(Math.max(this.camera.position.distanceTo(this.controls.target), 26), this.radius * 1.6);
    this.animateTo(p.clone(), p.clone().add(dir.multiplyScalar(dist)));
  }

  private animateTo(target: THREE.Vector3, pos: THREE.Vector3) {
    if (this.reduced) {
      this.tween = null;
      this.controls.target.copy(target);
      this.camera.position.copy(pos);
      this.controls.update();
      this.requestRender();
      return;
    }
    this.tween = { t0: performance.now(), dur: 650, fromT: this.controls.target.clone(), toT: target.clone(), fromP: this.camera.position.clone(), toP: pos.clone() };
    this.requestRender();
  }

  orbit(dTheta: number, dPhi: number) {
    const offset = this.camera.position.clone().sub(this.controls.target);
    const s = new THREE.Spherical().setFromVector3(offset);
    s.theta += dTheta;
    s.phi = Math.min(Math.PI - 0.05, Math.max(0.05, s.phi + dPhi));
    offset.setFromSpherical(s);
    this.camera.position.copy(this.controls.target).add(offset);
    this.controls.update();
    this.requestRender();
  }

  zoom(factor: number) {
    const offset = this.camera.position.clone().sub(this.controls.target);
    const len = Math.min(this.controls.maxDistance, Math.max(this.controls.minDistance, offset.length() * factor));
    this.camera.position.copy(this.controls.target).add(offset.setLength(len));
    this.controls.update();
    this.requestRender();
  }

  /* ---------------------------------------------------------------- rendering */

  requestRender = () => {
    if (this.raf || this.disposed || document.hidden) return;
    this.raf = requestAnimationFrame(this.frame);
  };

  private frame = (now: number) => {
    this.raf = 0;
    if (this.disposed) return;
    let again = false;
    if (this.tween) {
      const t = Math.min(1, (now - this.tween.t0) / this.tween.dur);
      const k = 1 - Math.pow(1 - t, 3);
      this.controls.target.lerpVectors(this.tween.fromT, this.tween.toT, k);
      this.camera.position.lerpVectors(this.tween.fromP, this.tween.toP, k);
      if (t >= 1) this.tween = null;
      else again = true;
    }
    const moved = this.controls.update();
    this.renderer.render(this.scene, this.camera);
    this.frames += 1;
    this.wrap.dataset.frames = String(this.frames);
    this.placeLabels();
    this.statsEl.textContent = `требований ${this.graph.nodes.length} · узлов замечаний ${this.wrap.dataset.findings} (включая отклонённые и группы) · кадров отрисовано ${this.frames}`;
    if (again || moved) this.requestRender();
  };

  private placeLabels() {
    const w = this.host.clientWidth;
    const h = this.host.clientHeight;
    const v = new THREE.Vector3();
    for (const n of this.nodes.values()) {
      const el = n.label;
      if (!el) continue;
      if (el.dataset.show !== "true" || !n.mesh.visible) { el.style.display = "none"; continue; }
      v.copy(n.mesh.position).project(this.camera);
      if (v.z > 1 || v.x < -1.1 || v.x > 1.1 || v.y < -1.1 || v.y > 1.1) { el.style.display = "none"; continue; }
      el.style.display = "block";
      el.style.left = ((v.x + 1) / 2) * w + "px";
      el.style.top = ((1 - v.y) / 2) * h + "px";
    }
  }

  private resize() {
    const w = Math.max(1, this.host.clientWidth);
    const h = Math.max(1, this.host.clientHeight);
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
    this.requestRender();
  }

  /* ---------------------------------------------------------------- pointer */

  private hit(ev: PointerEvent): NodeObj | null {
    const r = this.renderer.domElement.getBoundingClientRect();
    const p = new THREE.Vector2(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
    this.raycaster.setFromCamera(p, this.camera);
    const targets = [...this.nodes.values()].filter((n) => n.mesh.visible).map((n) => n.mesh);
    const found = this.raycaster.intersectObjects(targets, false)[0];
    return found ? this.nodes.get(found.object.userData.key as string) ?? null : null;
  }

  private onDown = (ev: PointerEvent) => { this.down = { x: ev.clientX, y: ev.clientY }; };
  private onUp = (ev: PointerEvent) => {
    const d = this.down;
    this.down = null;
    if (!d || Math.hypot(ev.clientX - d.x, ev.clientY - d.y) > 5 || ev.button !== 0) return;
    const n = this.hit(ev);
    this.onSelect(n ? n.pick : null);
  };
  private onMove = (ev: PointerEvent) => {
    if (ev.buttons) return;
    const n = this.hit(ev);
    const key = n?.key ?? null;
    if (key === this.hovered) return;
    this.hovered = key;
    this.renderer.domElement.style.cursor = key ? "pointer" : "";
    this.paint();
  };
  private onLeave = () => { if (this.hovered) { this.hovered = null; this.paint(); } };
  private onVisibility = () => { if (!document.hidden) this.requestRender(); else if (this.raf) { cancelAnimationFrame(this.raf); this.raf = 0; } };
  private onContextLost = (ev: Event) => { ev.preventDefault(); this.onLost("контекст WebGL потерян (видеодрайвер или нехватка памяти)"); };

  /* ---------------------------------------------------------------- cleanup */

  dispose() {
    this.disposed = true;
    if (this.raf) cancelAnimationFrame(this.raf);
    this.ro.disconnect();
    document.removeEventListener("visibilitychange", this.onVisibility);
    const el = this.renderer.domElement;
    el.removeEventListener("pointerdown", this.onDown);
    el.removeEventListener("pointerup", this.onUp);
    el.removeEventListener("pointermove", this.onMove);
    el.removeEventListener("pointerleave", this.onLeave);
    el.removeEventListener("webglcontextlost", this.onContextLost);
    this.controls.removeEventListener("change", this.requestRender);
    this.controls.dispose();
    this.releaseScene();
  }

  /** Frees the GPU resources, the canvas and the labels (also after a failed construction). */
  private releaseScene() {
    const el = this.renderer.domElement;
    const geos = new Set<THREE.BufferGeometry>();
    const mats = new Set<THREE.Material>();
    this.scene.traverse((o) => {
      const m = o as THREE.Mesh;
      if (m.geometry) geos.add(m.geometry);
      if (m.material) (Array.isArray(m.material) ? m.material : [m.material]).forEach((x) => mats.add(x));
    });
    geos.forEach((g) => g.dispose());
    mats.forEach((m) => m.dispose());
    this.renderer.dispose();
    this.renderer.forceContextLoss();
    el.remove();
    for (const n of this.nodes.values()) n.label?.remove();
    this.nodes.clear();
  }
}

export default function Graph3D(props: Graph3DProps) {
  const wrap = useRef<HTMLDivElement>(null);
  const host = useRef<HTMLDivElement>(null);
  const labels = useRef<HTMLDivElement>(null);
  const stats = useRef<HTMLDivElement>(null);
  const scene = useRef<Constellation | null>(null);
  const latest = useRef(props);
  latest.current = props;
  const { graph, all, visible, sel, resetTick, reduced, theme } = props;

  useEffect(() => {
    if (!wrap.current || !host.current || !labels.current || !stats.current) return;
    let c: Constellation;
    try {
      c = new Constellation(wrap.current, host.current, labels.current, stats.current, graph, all,
        (s) => latest.current.onSelect(s), (reason) => latest.current.onUnavailable(reason));
    } catch (error) {
      latest.current.onUnavailable(error instanceof Error ? error.message : String(error));
      return;
    }
    scene.current = c;
    return () => {
      c.dispose();
      scene.current = null;
    };
  }, [graph, all]);

  useEffect(() => { if (scene.current) scene.current.reduced = reduced; }, [reduced, graph, all]);
  useEffect(() => scene.current?.setVisible(visible), [visible, graph, all]);
  useEffect(() => scene.current?.setSelection(sel, true), [sel, graph, all]);
  useEffect(() => scene.current?.setTheme(), [theme]);
  useEffect(() => { if (resetTick) scene.current?.reset(); }, [resetTick]);

  const onKey = (e: KeyboardEvent) => {
    const c = scene.current;
    if (!c) return;
    const step = e.shiftKey ? 0.35 : 0.12;
    const keys: Record<string, () => void> = {
      ArrowLeft: () => c.orbit(step, 0), ArrowRight: () => c.orbit(-step, 0), ArrowUp: () => c.orbit(0, -step), ArrowDown: () => c.orbit(0, step),
      "+": () => c.zoom(0.85), "=": () => c.zoom(0.85), "-": () => c.zoom(1.18), "0": () => c.reset(), Home: () => c.reset(),
      Escape: () => latest.current.onSelect(null),
    };
    const run = keys[e.key];
    if (run) { e.preventDefault(); run(); }
  };

  return (
    <div className="g3d-wrap" ref={wrap} data-testid="graph-3d" tabIndex={0} role="application" onKeyDown={onKey}
      aria-label="3D-созвездие требований. Перетаскивание — вращение, колесо — масштаб, правая кнопка или Shift — сдвиг. С клавиатуры: стрелки — вращение, плюс и минус — масштаб, 0 — исходный вид, Esc — снять выбор.">
      <div ref={host} style={{ position: "absolute", inset: 0 }} />
      <div className="g3d-labels" ref={labels} aria-hidden="true" />
      <div className="g3d-help" aria-hidden="true">Перетаскивание — вращение · колесо — масштаб · правая кнопка — сдвиг · клик — выбор</div>
      <div className="g3d-stats" ref={stats} data-testid="g3d-stats" aria-live="off" />
    </div>
  );
}
