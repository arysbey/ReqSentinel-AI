import { useCallback, useEffect, useState, type ReactNode } from "react";
import { Drawer, ModeBadge, VerdictBadge } from "./components";
import { Icon, Logo } from "./icons";
import { NAV, NAV_GROUPS, navByPath } from "./nav";
import { CommandPalette } from "./palette";
import { usePrefs, type Density, type GraphMode, type MotionPref, type ThemePref } from "./prefs";
import { href, useRoute } from "./router";
import { useWorkspace } from "./store";
import { useToast } from "./toast";
import { TOUR, TOUR_EVENT, Tour } from "./tour";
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

const VIEWS: Record<string, () => ReactNode> = {
  home: () => <Command />, studio: () => <Studio />, requirements: () => <Requirements />, evidence: () => <Evidence />,
  graph: () => <Graph />, decisions: () => <Decisions />, reports: () => <Reports />, benchmark: () => <Benchmark />,
  value: () => <Value />, monitor: () => <Monitor />,
};

function Choice<T extends string>({ value, options, onChange, label, testId }: {
  value: T; options: { v: T; label: string; icon?: string }[]; onChange: (v: T) => void; label: string; testId: string;
}) {
  return (
    <div className="seg" role="radiogroup" aria-label={label} data-testid={testId}>
      {options.map((o) => (
        <button key={o.v} type="button" role="radio" aria-checked={value === o.v} className={value === o.v ? "on" : ""} onClick={() => onChange(o.v)}
          data-testid={testId + "-" + o.v}>
          {o.icon ? <Icon name={o.icon} size={15} /> : null}{o.label}
        </button>
      ))}
    </div>
  );
}

function Settings({ onClose, onTour }: { onClose: () => void; onTour: () => void }) {
  const { prefs, set, reset } = usePrefs();
  const { notify } = useToast();
  return (
    <Drawer title="Настройки интерфейса" onClose={onClose} testId="settings">
      <p className="muted small">Хранятся только в этом браузере. Ключ API и настройки сервера здесь не хранятся и в браузер не передаются.</p>
      <div className="setting">
        <div className="setting-title"><Icon name="sun" size={16} />Тема</div>
        <Choice<ThemePref> value={prefs.theme} onChange={(v) => set("theme", v)} label="Тема" testId="pref-theme"
          options={[{ v: "system", label: "Как в системе", icon: "system" }, { v: "dark", label: "Тёмная", icon: "moon" }, { v: "light", label: "Светлая", icon: "sun" }]} />
      </div>
      <div className="setting">
        <div className="setting-title"><Icon name="spark" size={16} />Анимация</div>
        <Choice<MotionPref> value={prefs.motion} onChange={(v) => set("motion", v)} label="Анимация" testId="pref-motion"
          options={[{ v: "system", label: "Как в системе" }, { v: "reduced", label: "Уменьшенная" }, { v: "full", label: "Полная" }]} />
        <p className="muted xs">«Как в системе» следует настройке «уменьшить движение» операционной системы. Анимация никогда не задерживает данные.</p>
      </div>
      <div className="setting">
        <div className="setting-title"><Icon name="layers" size={16} />Плотность</div>
        <Choice<Density> value={prefs.density} onChange={(v) => set("density", v)} label="Плотность" testId="pref-density"
          options={[{ v: "comfortable", label: "Обычная" }, { v: "compact", label: "Компактная" }]} />
      </div>
      <div className="setting">
        <div className="setting-title"><Icon name="graph" size={16} />Граф по умолчанию</div>
        <Choice<GraphMode> value={prefs.graphMode} onChange={(v) => set("graphMode", v)} label="Режим графа" testId="pref-graph"
          options={[{ v: "2d", label: "2D-схема", icon: "square" }, { v: "3d", label: "3D-созвездие", icon: "box" }]} />
      </div>
      <div className="switch-row">
        <div><div className="strong">Режим презентации</div><div className="muted xs">Крупный текст, свёрнутая навигация. Пометки LIVE, REPLAY, MOCK остаются.</div></div>
        <button type="button" className={"btn" + (prefs.present ? " primary" : "")} aria-pressed={prefs.present} onClick={() => set("present", !prefs.present)} data-testid="pref-present">
          <Icon name="present" size={16} />{prefs.present ? "Включён" : "Выключен"}
        </button>
      </div>
      <div className="switch-row">
        <div><div className="strong">Обзор продукта</div><div className="muted xs">{TOUR.length} коротких шагов по основным экранам.</div></div>
        <button type="button" className="btn" onClick={() => { onClose(); onTour(); }} data-testid="start-tour"><Icon name="play" size={16} />Начать</button>
      </div>
      <div className="switch-row">
        <div><div className="strong">Сбросить настройки</div><div className="muted xs">Тема, анимация, плотность, размеры панелей и режим графа.</div></div>
        <button type="button" className="btn" onClick={() => { reset(); notify("Настройки интерфейса сброшены", "info"); }}><Icon name="reset" size={16} />Сбросить</button>
      </div>
    </Drawer>
  );
}

export function App() {
  const route = useRoute();
  const { runs, currentId, setCurrentId, detail, statusError } = useWorkspace();
  const { prefs, set, theme } = usePrefs();
  const [open, setOpen] = useState(false);
  const [palette, setPalette] = useState(false);
  const [settings, setSettings] = useState(false);
  const [tourStep, setTourStep] = useState<number | null>(null);
  const active = navByPath(route.path);
  const collapsed = prefs.navCollapsed || prefs.present;

  useEffect(() => {
    setOpen(false);
    document.title = active.label + " — ReqSentinel AI";
  }, [route.path, active.label]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const typing = e.target instanceof HTMLElement && (e.target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(e.target.tagName));
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); setPalette(true); }
      else if (e.key === "/" && !typing && !e.ctrlKey && !e.metaKey && !e.altKey) { e.preventDefault(); setPalette(true); }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, []);

  const startTour = useCallback(() => setTourStep(0), []);
  useEffect(() => {
    window.addEventListener(TOUR_EVENT, startTour);
    return () => window.removeEventListener(TOUR_EVENT, startTour);
  }, [startTour]);
  const closeTour = useCallback(() => { setTourStep(null); set("tourSeen", true); }, [set]);
  const closePalette = useCallback(() => setPalette(false), []);
  const closeSettings = useCallback(() => setSettings(false), []);

  const readable = runs.filter((r) => !r.error);
  const doc = detail?.meta.title ?? detail?.meta.document_name;

  return (
    <div className={"shell" + (collapsed ? " collapsed" : "")}>
      <a className="skip" href="#main" onClick={(e) => { e.preventDefault(); document.getElementById("main")?.focus(); }}>
        К содержимому
      </a>
      <aside className={"sidebar" + (open ? " open" : "")} aria-label="Основная навигация">
        <a className="brand" href={href("/")} aria-label="ReqSentinel AI — командный центр">
          <Logo />
          <div className="brand-text">
            <div className="brand-name">ReqSentinel <b>AI</b></div>
            <div className="brand-sub">Контроль качества требований</div>
          </div>
        </a>
        <nav className="nav">
          {NAV_GROUPS.map((group) => (
            <div className="nav-group" key={group} role="group" aria-label={group}>
              <div className="nav-head" aria-hidden="true">{group}</div>
              {NAV.filter((n) => n.group === group).map((n) => (
                <a key={n.key} href={href(n.path)} className={"nav-item" + (n.key === active.key ? " active" : "")}
                  aria-current={n.key === active.key ? "page" : undefined} data-testid={"nav-" + n.key} title={collapsed ? n.label : undefined}>
                  <Icon name={n.icon} />
                  <span className="nav-label">{n.label}</span>
                </a>
              ))}
            </div>
          ))}
        </nav>
        <div className="sidebar-foot">
          <div className="side-note"><Icon name="confirmed" size={13} /> Локальный сервер. Ключ API хранится только на сервере и в интерфейс не передаётся.</div>
          <button type="button" className="btn ghost sm collapse-btn" onClick={() => set("navCollapsed", !prefs.navCollapsed)} disabled={prefs.present}
            aria-label={collapsed ? "Развернуть навигацию" : "Свернуть навигацию"} aria-pressed={collapsed} data-testid="nav-collapse">
            <Icon name={collapsed ? "uncollapse" : "collapse"} size={16} /><span className="nav-label">{collapsed ? "Развернуть" : "Свернуть"}</span>
          </button>
        </div>
      </aside>
      <div className="main-col">
        <header className="topbar">
          <button type="button" className="btn ghost icon-only menu-btn" aria-label="Открыть меню" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
            <Icon name="menu" />
          </button>
          <nav className="crumbs" aria-label="Где вы находитесь">
            <span>{active.group}</span>
            <Icon name="next" size={14} />
            <span className="here" aria-current="page">{active.label}</span>
          </nav>
          <div className="run-chip">
            <span className="tb-label">{doc ? "Документ и прогон" : "Текущий прогон"}</span>
            <select className="run-select" data-testid="run-select" aria-label="Текущий прогон" value={currentId ?? ""}
              onChange={(e) => setCurrentId(e.target.value)} disabled={readable.length === 0}>
              {readable.length === 0 ? <option value="">нет прогонов</option> : null}
              {readable.map((r) => (
                <option key={r.id} value={r.id}>
                  {r.id} · {r.mode}
                </option>
              ))}
            </select>
          </div>
          <button type="button" className="btn search-btn" onClick={() => setPalette(true)} aria-label="Поиск (Ctrl+K)" data-testid="open-palette" data-tour="search">
            <Icon name="find" size={16} /><span className="label-short">Поиск<span className="label-long"> по требованиям и замечаниям</span></span>
            <span className="kbd">Ctrl K</span>
          </button>
          <div className="topbar-meta">
            {detail ? <VerdictBadge verdict={detail.meta.verdict} /> : null}
            <ModeBadge mode={detail?.meta.mode} testId="mode-badge" />
          </div>
          <button type="button" className="btn ghost icon-only" onClick={() => set("theme", theme === "dark" ? "light" : "dark")}
            aria-label={theme === "dark" ? "Светлая тема" : "Тёмная тема"} title={theme === "dark" ? "Светлая тема" : "Тёмная тема"} data-testid="theme-toggle">
            <Icon name={theme === "dark" ? "sun" : "moon"} />
          </button>
          <button type="button" className="btn ghost icon-only" onClick={() => setSettings(true)} aria-label="Настройки интерфейса" title="Настройки интерфейса" data-testid="open-settings">
            <Icon name="settings" />
          </button>
        </header>
        {statusError ? (
          <div className="alert crit" role="alert" style={{ margin: "12px 28px 0" }}>
            <Icon name="alert" />
            <div>{statusError.message} {statusError.hint ?? ""}</div>
          </div>
        ) : null}
        <main id="main" tabIndex={-1} className="content">
          <div className="page" key={active.key}>
            {VIEWS[active.key]()}
          </div>
        </main>
      </div>
      {open ? <div className="scrim" onClick={() => setOpen(false)} aria-hidden="true" /> : null}
      <CommandPalette open={palette} onClose={closePalette} />
      {settings ? <Settings onClose={closeSettings} onTour={startTour} /> : null}
      {tourStep !== null ? <Tour step={tourStep} onStep={setTourStep} onClose={closeTour} /> : null}
    </div>
  );
}
