import type { ReactNode } from "react";
import { errorText } from "./api";
import {
  ASSURANCE_LABEL, CATEGORY_LABEL, MODE_NOTE, SEVERITY_LABEL, VERDICT_LABEL, fmtDate, fmtNum, verdictTone,
} from "./labels";
import { useWorkspace } from "./store";
import type { Assurance, Category, Counts, RunCard, Severity, Verdict } from "./types";

export function ModeBadge({ mode, testId }: { mode: string | undefined; testId?: string }) {
  if (!mode) return null;
  const tone = mode === "LIVE" ? "live" : "warn";
  return (
    <span className={"badge mode " + tone} data-testid={testId} title={MODE_NOTE[mode] ?? ""}>
      {mode}
    </span>
  );
}

export function VerdictBadge({ verdict, testId }: { verdict: Verdict | string | null | undefined; testId?: string }) {
  if (!verdict) return <span className="badge muted">Вывод не сформирован</span>;
  return (
    <span className={"badge verdict " + verdictTone(verdict)} data-testid={testId}>
      {VERDICT_LABEL[verdict] ?? verdict}
    </span>
  );
}

export function AssuranceTag({ value, full }: { value: Assurance; full?: boolean }) {
  const suffix = full && value === "unverified" ? ", не подтверждён" : "";
  return (
    <span className={"badge assurance a-" + value} data-testid={"assurance-" + value}>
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

export function Spinner({ label }: { label: string }) {
  return (
    <div className="state" role="status">
      {label}
    </div>
  );
}

export function ErrorBox({ error, testId }: { error: unknown; testId?: string }) {
  const { message, hint } = errorText(error);
  return (
    <div className="alert crit" role="alert" data-testid={testId}>
      <strong>{message}</strong>
      {hint ? <div className="hint">{hint}</div> : null}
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
        <span className="muted">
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

export function Icon({ name }: { name: string }) {
  const paths: Record<string, string> = {
    home: "M3 11l9-8 9 8M5 10v10h14V10",
    doc: "M6 3h9l4 4v14H6zM14 3v5h5",
    list: "M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01",
    search: "M11 4a7 7 0 100 14 7 7 0 000-14zM21 21l-5-5",
    graph: "M6 6a2 2 0 100 4 2 2 0 000-4zM18 4a2 2 0 100 4 2 2 0 000-4zM12 16a2 2 0 100 4 2 2 0 000-4zM8 9l3 7M16 7l-3 9",
    question: "M9 9a3 3 0 116 0c0 2-3 2-3 5M12 18h.01",
    report: "M5 3h14v18H5zM9 8h6M9 12h6M9 16h4",
    bench: "M4 20V10M10 20V4M16 20v-8M22 20H2",
    coin: "M12 3a9 9 0 100 18 9 9 0 000-18zM9 10h5a2 2 0 010 4H9M12 7v10",
    pulse: "M3 12h4l3-8 4 16 3-8h4",
    menu: "M4 6h16M4 12h16M4 18h16",
  };
  return (
    <svg className="icon" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={paths[name] ?? ""} />
    </svg>
  );
}
