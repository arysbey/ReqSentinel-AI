import { useEffect, useState, type ReactNode } from "react";
import { Icon, ModeBadge, VerdictBadge } from "./components";
import { href, useRoute } from "./router";
import { useWorkspace } from "./store";
import { Benchmark } from "./pages/Benchmark";
import { Command } from "./pages/Command";
import { Decisions } from "./pages/Decisions";
import { Evidence } from "./pages/Evidence";
import { Graph } from "./pages/Graph";
import { Monitor } from "./pages/Monitor";
import { Reports } from "./pages/Reports";
import { Requirements } from "./pages/Requirements";
import { Studio } from "./pages/Studio";
import { Value } from "./pages/Value";

interface NavItem { key: string; path: string; label: string; icon: string; view: () => ReactNode }

const NAV: NavItem[] = [
  { key: "home", path: "/", label: "Командный центр", icon: "home", view: () => <Command /> },
  { key: "studio", path: "/studio", label: "Документы", icon: "doc", view: () => <Studio /> },
  { key: "requirements", path: "/requirements", label: "Требования", icon: "list", view: () => <Requirements /> },
  { key: "evidence", path: "/evidence", label: "Доказательства", icon: "search", view: () => <Evidence /> },
  { key: "graph", path: "/graph", label: "Граф конфликтов", icon: "graph", view: () => <Graph /> },
  { key: "decisions", path: "/decisions", label: "Очередь решений", icon: "question", view: () => <Decisions /> },
  { key: "reports", path: "/reports", label: "Отчёты", icon: "report", view: () => <Reports /> },
  { key: "benchmark", path: "/benchmark", label: "Оценка качества", icon: "bench", view: () => <Benchmark /> },
  { key: "value", path: "/value", label: "Бизнес-эффект", icon: "coin", view: () => <Value /> },
  { key: "monitor", path: "/monitor", label: "Монитор прогона", icon: "pulse", view: () => <Monitor /> },
];

export function App() {
  const route = useRoute();
  const { runs, currentId, setCurrentId, detail, statusError } = useWorkspace();
  const [open, setOpen] = useState(false);
  const active = NAV.find((n) => n.path === route.path) ?? NAV[0];

  useEffect(() => {
    setOpen(false);
    document.title = active.label + " — ReqSentinel AI";
  }, [route.path, active.label]);

  const readable = runs.filter((r) => !r.error);

  return (
    <div className="shell">
      <a className="skip" href="#main" onClick={(e) => { e.preventDefault(); document.getElementById("main")?.focus(); }}>
        К содержимому
      </a>
      <aside className={"sidebar" + (open ? " open" : "")} aria-label="Основная навигация">
        <div className="brand">
          <div className="logo" aria-hidden="true">RS</div>
          <div>
            <div className="brand-name">ReqSentinel AI</div>
            <div className="brand-sub">Контроль качества требований</div>
          </div>
        </div>
        <nav>
          {NAV.map((n) => (
            <a
              key={n.key}
              href={href(n.path)}
              className={"nav-item" + (n.key === active.key ? " active" : "")}
              aria-current={n.key === active.key ? "page" : undefined}
              data-testid={"nav-" + n.key}
            >
              <Icon name={n.icon} />
              <span>{n.label}</span>
            </a>
          ))}
        </nav>
        <div className="sidebar-foot muted">Локальный сервер. Ключ API хранится только на сервере и в интерфейс не передаётся.</div>
      </aside>
      <div className="main-col">
        <header className="topbar">
          <button
            type="button"
            className="menu-btn"
            aria-label="Открыть меню"
            aria-expanded={open}
            onClick={() => setOpen((v) => !v)}
          >
            <Icon name="menu" />
          </button>
          <div className="topbar-title">
            <span className="tb-label">Текущий прогон</span>
            <select
              className="run-select"
              data-testid="run-select"
              aria-label="Текущий прогон"
              value={currentId ?? ""}
              onChange={(e) => setCurrentId(e.target.value)}
              disabled={readable.length === 0}
            >
              {readable.length === 0 ? <option value="">нет прогонов</option> : null}
              {readable.map((r) => (
                <option key={r.id} value={r.id}>
                  {r.id} · {r.mode}
                </option>
              ))}
            </select>
          </div>
          <div className="topbar-meta">
            {detail ? <VerdictBadge verdict={detail.meta.verdict} /> : null}
            <ModeBadge mode={detail?.meta.mode} testId="mode-badge" />
          </div>
        </header>
        {statusError ? (
          <div className="alert crit" role="alert">
            {statusError.message} {statusError.hint ?? ""}
          </div>
        ) : null}
        <main id="main" tabIndex={-1} className="content">
          {active.view()}
        </main>
      </div>
      {open ? <div className="scrim" onClick={() => setOpen(false)} aria-hidden="true" /> : null}
    </div>
  );
}
