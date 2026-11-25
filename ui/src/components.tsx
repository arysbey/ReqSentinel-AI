import { Component, useEffect, useId, useRef, useState, type ErrorInfo, type ReactNode } from "react";
import { errorText } from "./api";
import { Icon } from "./icons";
import {
  ASSURANCE_LABEL, CATEGORY_LABEL, MODE_NOTE, SEVERITY_LABEL, VERDICT_LABEL, fmtDate, fmtNum, verdictTone,
} from "./labels";
import { useWorkspace } from "./store";
import type { Assurance, Category, Counts, RunCard, Severity, Verdict } from "./types";

export { Icon } from "./icons";

const VERDICT_ICON: Record<string, string> = { ok: "done", warn: "alert", crit: "failed", muted: "pending" };
const ASSURANCE_ICON: Record<Assurance, string> = {
  established_by_rule: "confirmed", critic_supported: "confirmed", unverified: "candidate", rejected: "rejected",
};

export function ModeBadge({ mode, testId }: { mode: string | undefined; testId?: string }) {
  if (!mode) return null;
  const tone = mode === "LIVE" ? "live" : "warn";
  return (
    <span className={"badge mode " + tone} data-testid={testId} title={MODE_NOTE[mode] ?? ""}>
      <Icon name={mode === "LIVE" ? "dot" : "alert"} size={13} />
      {mode}
    </span>
  );
}

export function VerdictBadge({ verdict, testId }: { verdict: Verdict | string | null | undefined; testId?: string }) {
  if (!verdict) return <span className="badge muted">Вывод не сформирован</span>;
  const tone = verdictTone(verdict);
  return (
    <span className={"badge verdict " + tone} data-testid={testId}>
      <Icon name={VERDICT_ICON[tone]} size={13} />
      {VERDICT_LABEL[verdict] ?? verdict}
    </span>
  );
}

export function AssuranceTag({ value, full }: { value: Assurance; full?: boolean }) {
  const suffix = full && value === "unverified" ? ", не подтверждён" : "";
  return (
    <span className={"badge assurance a-" + value} data-testid={"assurance-" + value}>
      <Icon name={ASSURANCE_ICON[value]} size={13} />
      {ASSURANCE_LABEL[value]}
      {suffix}
    </span>
  );
}

export function CategoryTag({ value }: { value: Category }) {
  return <span className={"badge cat c-" + value}>{CATEGORY_LABEL[value]}</span>;
}

export function SeverityTag({ value }: { value: Severity | null | undefined }) {
  if (!value) return <span className="badge muted">—</span>;
  return <span className={"badge sev s-" + value}>{SEVERITY_LABEL[value]}</span>;
}

/** Loading placeholder: the label is announced, the shapes only hint at the layout that will appear. */
export function Spinner({ label, shape = "page" }: { label: string; shape?: "page" | "line" }) {
  return (
    <div className="skeleton" role="status" aria-live="polite">
      <span className="sr">{label}</span>
      <div className="muted small" aria-hidden="true">{label}</div>
      {shape === "page" ? (
        <>
          <div className="sk tall" aria-hidden="true" />
          <div className="grid cols-3" aria-hidden="true"><div className="sk mid" /><div className="sk mid" /><div className="sk mid" /></div>
        </>
      ) : <div className="sk" aria-hidden="true" />}
    </div>
  );
}

export function ErrorBox({ error, testId }: { error: unknown; testId?: string }) {
  const { message, hint } = errorText(error);
  return (
    <div className="alert crit" role="alert" data-testid={testId}>
      <Icon name="alert" />
      <div>
        <strong>{message}</strong>
        {hint ? <div className="hint">{hint}</div> : null}
      </div>
    </div>
  );
}

export function Note({ tone = "warn", children, testId, icon }: { tone?: "warn" | "info" | "crit" | "muted"; children: ReactNode; testId?: string; icon?: string }) {
  return (
    <div className={"alert " + (tone === "muted" ? "muted-alert" : tone)} role="note" data-testid={testId}>
      <Icon name={icon ?? (tone === "info" || tone === "muted" ? "info" : "alert")} />
      <div>{children}</div>
    </div>
  );
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="empty">
      <div className="empty-title">{title}</div>
      {children ? <div className="muted">{children}</div> : null}
    </div>
  );
}

export function PageHeader({ title, subtitle, actions }: { title: string; subtitle?: string; actions?: ReactNode }) {
  return (
    <header className="page-head">
      <div>
        <h1>{title}</h1>
        {subtitle ? <p className="muted">{subtitle}</p> : null}
      </div>
      {actions ? <div className="page-actions">{actions}</div> : null}
    </header>
  );
}

export function commitShort(c: string | null | undefined): string {
  return c ? c.slice(0, 7) : "неизвестен";
}

/** Mode, origin and provenance of the current run: shown on every screen that displays run data. */
export function RunBanner({ meta, showProvenance }: { meta: RunCard; showProvenance?: boolean }) {
  const historical = meta.kind === "historical";
  const notLive = meta.mode !== "LIVE";
  return (
    <section className={"banner " + (notLive ? "warn" : "")} aria-label="Происхождение результата" data-testid="run-banner">
      <div className="banner-line">
        <ModeBadge mode={meta.mode} />
        <VerdictBadge verdict={meta.verdict} />
        <span className="strong">{meta.title ?? meta.document_name}</span>
        <span className="muted small">
          {historical ? "Исторический прогон" : "Прогон рабочего пространства"} · {meta.model} · коммит {commitShort(meta.git_commit)}
          {meta.git_dirty ? " (+ изменения)" : ""} · {fmtDate(meta.started_at)}
        </span>
      </div>
      {notLive && meta.mode ? <div className="banner-note">{MODE_NOTE[meta.mode]}</div> : null}
      {showProvenance && meta.provenance ? <div className="banner-note muted" data-testid="provenance">{meta.provenance}</div> : null}
    </section>
  );
}

/** Wraps a run screen: shows loading, empty and error states, then the banner and the content. */
export function RunScreen({
  title, subtitle, provenance, actions, children,
}: {
  title: string; subtitle?: string; provenance?: boolean; actions?: ReactNode;
  children: (d: NonNullable<ReturnType<typeof useWorkspace>["detail"]>) => ReactNode;
}) {
  const { detail, detailLoading, detailError, runsLoaded, currentId } = useWorkspace();
  return (
    <>
      <PageHeader title={title} subtitle={subtitle} actions={actions} />
      {detailError ? <ErrorBox error={detailError} /> : null}
      {!runsLoaded || (detailLoading && !detail) ? <Spinner label="Загрузка результата…" /> : null}
      {runsLoaded && !currentId && !detailError ? (
        <Empty title="Нет сохранённых прогонов">Загрузите документ на экране «Документы» или сохраните прогон командой review.</Empty>
      ) : null}
      {detail ? (
        <>
          <RunBanner meta={detail.meta} showProvenance={provenance} />
          {children(detail)}
        </>
      ) : null}
    </>
  );
}

export function CountsBar({ counts }: { counts: Counts }) {
  return (
    <div className="counts" aria-label="Счётчики замечаний">
      <div className="count">
        <span className="num" data-testid="count-confirmed">{fmtNum(counts.confirmed)}</span>
        <span className="lbl">подтверждено</span>
        <span className="sub">программно {fmtNum(counts.established)} · критиком {fmtNum(counts.critic_supported)}</span>
      </div>
      <div className="count cand">
        <span className="num" data-testid="count-unverified">{fmtNum(counts.unverified)}</span>
        <span className="lbl">кандидаты, не подтверждены</span>
        <span className="sub">семантическая проверка не выполнялась</span>
      </div>
      <div className="count">
        <span className="num" data-testid="count-questions">{fmtNum(counts.questions)}</span>
        <span className="lbl">вопросов владельцу</span>
      </div>
      <div className="count">
        <span className="num">{fmtNum(counts.recommendations)}</span>
        <span className="lbl">рекомендаций</span>
      </div>
      <div className="count">
        <span className="num">{fmtNum(counts.rejected)}</span>
        <span className="lbl">отклонено</span>
      </div>
      <div className="count">
        <span className="num">{fmtNum(counts.requirements)}</span>
        <span className="lbl">требований</span>
      </div>
    </div>
  );
}

/** A headline number with its label; the value is the exact count from the result, never animated through others. */
export function Stat({ label, value, sub, icon, tone, href, testId }: {
  label: ReactNode; value: ReactNode; sub?: ReactNode; icon: string; tone?: "ok" | "warn" | "crit" | "violet" | "info"; href?: string; testId?: string;
}) {
  const body = (
    <>
      <span className="stat-label"><Icon name={icon} size={16} />{label}</span>
      <span className="stat-value" data-testid={testId}>{value}</span>
      {sub ? <span className="stat-sub">{sub}</span> : null}
    </>
  );
  const cls = "stat" + (tone ? " t-" + tone : "");
  return href ? <a className={cls} href={href}>{body}</a> : <div className={cls}>{body}</div>;
}

/** Technical term with an explanation on hover and keyboard focus. */
export function Term({ children, tip }: { children: ReactNode; tip: string }) {
  const id = useId();
  return (
    <span className="term" tabIndex={0} aria-describedby={id}>
      {children}
      <span className="term-tip" role="tooltip" id={id}>{tip}</span>
    </span>
  );
}

export interface Part { key: string; label: string; value: number; color: string; hatch?: boolean; note?: string }

function useTip() {
  const [tip, setTip] = useState<{ text: string; x: number; y: number } | null>(null);
  const show = (text: string, el: Element) => {
    const r = el.getBoundingClientRect();
    setTip({ text, x: Math.min(window.innerWidth - 290, Math.max(8, r.left + r.width / 2 - 60)), y: r.top - 38 });
  };
  const node = tip ? <div className="chart-tip" style={{ left: tip.x, top: Math.max(8, tip.y) }} aria-hidden="true">{tip.text}</div> : null;
  return { show, hide: () => setTip(null), node };
}

/** One whole split into parts (segmented bar) with a legend, hover/focus tooltips and a table view. */
export function SegBar({ parts, total, label, thin, unit = "", testId, table = true }: {
  parts: Part[]; total?: number; label: string; thin?: boolean; unit?: string; testId?: string; table?: boolean;
}) {
  const sum = total ?? parts.reduce((s, p) => s + p.value, 0);
  const shown = parts.filter((p) => p.value > 0);
  const { show, hide, node } = useTip();
  const share = (v: number) => (sum ? Math.round((v / sum) * 1000) / 10 : 0);
  const text = (p: Part) => `${p.label}: ${fmtNum(p.value)}${unit}${sum ? " (" + share(p.value).toLocaleString("ru-RU") + " %)" : ""}${p.note ? " · " + p.note : ""}`;
  return (
    <div className="chart" data-testid={testId}>
      <div className={"segbar" + (thin ? " thin" : "")} role="img" aria-label={label + ": " + (shown.length ? shown.map(text).join("; ") : "нет данных")}>
        {shown.map((p) => (
          <span key={p.key} className={"part" + (p.hatch ? " hatch" : "")} style={{ flexGrow: p.value, flexBasis: 0, backgroundColor: p.color }}
            tabIndex={0} aria-label={text(p)} onMouseEnter={(e) => show(text(p), e.currentTarget)} onMouseLeave={hide}
            onFocus={(e) => show(text(p), e.currentTarget)} onBlur={hide} data-part={p.key}>
            {!thin && sum && p.value / sum > 0.12 ? fmtNum(p.value) : null}
          </span>
        ))}
      </div>
      <ul className="legend-list">
        {parts.map((p) => (
          <li key={p.key}><i className={"key" + (p.hatch ? " hatch" : "")} style={{ backgroundColor: p.color }} />{p.label} <span className="v">{fmtNum(p.value)}</span></li>
        ))}
      </ul>
      {table ? <ChartTable caption={label} rows={parts.map((p) => [p.label, fmtNum(p.value) + unit, sum ? share(p.value).toLocaleString("ru-RU") + " %" : "—"])} head={["Часть", "Значение", "Доля"]} /> : null}
      {node}
    </div>
  );
}

export interface BarItem { key: string; label: string; parts: Part[]; display?: string }

/** Horizontal bars on one shared scale; each bar may be stacked. Values are printed at the bar end. */
export function BarList({ items, label, max, testId }: { items: BarItem[]; label: string; max?: number; testId?: string }) {
  const top = max ?? Math.max(1, ...items.map((i) => i.parts.reduce((s, p) => s + p.value, 0)));
  const { show, hide, node } = useTip();
  return (
    <div className="bars" role="list" aria-label={label} data-testid={testId}>
      {items.map((item) => {
        const total = item.parts.reduce((s, p) => s + p.value, 0);
        const desc = item.label + ": " + (item.display ?? fmtNum(total)) + (item.parts.length > 1 ? " (" + item.parts.map((p) => p.label + " " + fmtNum(p.value)).join(", ") + ")" : "");
        return (
          <div className="bar-row" role="listitem" key={item.key} aria-label={desc}>
            <span className="name" title={item.label}>{item.label}</span>
            <span className="bar-track" aria-hidden="true">
              {item.parts.filter((p) => p.value > 0).map((p) => (
                <span key={p.key} className={"part" + (p.hatch ? " hatch" : "")} style={{ flexGrow: p.value, flexBasis: 0, backgroundColor: p.color }}
                  onMouseEnter={(e) => show(item.label + " · " + p.label + ": " + fmtNum(p.value), e.currentTarget)} onMouseLeave={hide} />
              ))}
              <span style={{ flexGrow: Math.max(0, top - total), flexBasis: 0 }} />
            </span>
            <span className="val">{item.display ?? fmtNum(total)}</span>
          </div>
        );
      })}
      {node}
    </div>
  );
}

export function ChartTable({ caption, head, rows }: { caption: string; head: string[]; rows: (string | number)[][] }) {
  return (
    <details className="table-toggle">
      <summary>Таблица значений</summary>
      <table className="data">
        <caption className="sr">{caption}</caption>
        <thead><tr>{head.map((h) => <th key={h} scope="col">{h}</th>)}</tr></thead>
        <tbody>{rows.map((r, i) => <tr key={i}>{r.map((c, j) => <td key={j} className={j ? "num" : ""}>{c}</td>)}</tr>)}</tbody>
      </table>
    </details>
  );
}

/** Side panel with dialog semantics: focus moves in, Escape closes, focus returns to where it was. */
export function Drawer({ title, onClose, children, testId }: { title: ReactNode; onClose: () => void; children: ReactNode; testId?: string }) {
  const panel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    panel.current?.focus();
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") { e.stopPropagation(); onClose(); } };
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
      before?.focus?.();
    };
  }, [onClose]);
  return (
    <>
      <div className="drawer-scrim" onClick={onClose} aria-hidden="true" />
      <div className="drawer" role="dialog" aria-modal="true" aria-label={typeof title === "string" ? title : undefined} tabIndex={-1} ref={panel} data-testid={testId}>
        <div className="drawer-head">
          <h2>{title}</h2>
          <button type="button" className="btn ghost icon-only" onClick={onClose} aria-label="Закрыть панель"><Icon name="close" /></button>
        </div>
        <div className="drawer-body">{children}</div>
      </div>
    </>
  );
}

/** Modal dialog on the native <dialog> element (focus trap, Escape and the backdrop come from the browser). */
export function Modal({ open, onClose, label, className, children, testId }: {
  open: boolean; onClose: () => void; label: string; className?: string; children: ReactNode; testId?: string;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (open && !d.open) d.showModal();
    if (!open && d.open) d.close();
  }, [open]);
  return (
    // The native "close" event is queued: if the dialog was reopened meanwhile (Ctrl+K right after Enter), it is stale.
    <dialog ref={ref} className={"modal " + (className ?? "")} aria-label={label} onClose={() => { if (!ref.current?.open) onClose(); }} data-testid={testId}
      onClick={(e) => { if (e.target === ref.current) onClose(); }}>
      {open ? children : null}
    </dialog>
  );
}

/** A visualisation that fails must not take the review workflow down with it. */
export class ErrorBoundary extends Component<{ fallback: (error: Error) => ReactNode; children: ReactNode; resetKey?: string }, { error: Error | null }> {
  state: { error: Error | null } = { error: null };
  static getDerivedStateFromError(error: Error) {
    return { error };
  }
  componentDidCatch(error: Error, info: ErrorInfo) {
    console.warn("Визуализация остановлена:", error.message, info.componentStack?.split("\n")[1] ?? "");
  }
  componentDidUpdate(prev: { resetKey?: string }) {
    if (prev.resetKey !== this.props.resetKey && this.state.error) this.setState({ error: null });
  }
  render() {
    return this.state.error ? this.props.fallback(this.state.error) : this.props.children;
  }
}
