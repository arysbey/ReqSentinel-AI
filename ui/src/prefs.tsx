import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";

/**
 * Local interface preferences. Only presentation settings live here (theme, motion, density, panel sizes, graph
 * mode, presentation mode, tour state); nothing about the server, the model or credentials is ever stored in the
 * browser.
 */
export type ThemePref = "system" | "dark" | "light";
export type MotionPref = "system" | "reduced" | "full";
export type Density = "comfortable" | "compact";
export type GraphMode = "2d" | "3d";

export interface Prefs {
  theme: ThemePref;
  motion: MotionPref;
  density: Density;
  graphMode: GraphMode;
  evidenceSplit: number; // width of the finding panel, percent of the inspector
  navCollapsed: boolean;
  present: boolean;
  tourSeen: boolean;
}

export const PREFS_KEY = "reqsentinel.prefs";
export const DEFAULT_PREFS: Prefs = {
  theme: "system", motion: "system", density: "comfortable", graphMode: "2d", evidenceSplit: 42,
  navCollapsed: false, present: false, tourSeen: false,
};
export const SPLIT_MIN = 28;
export const SPLIT_MAX = 68;

const pick = <T extends string>(value: unknown, allowed: readonly T[], fallback: T): T =>
  typeof value === "string" && (allowed as readonly string[]).includes(value) ? (value as T) : fallback;

export function readPrefs(): Prefs {
  let raw: Record<string, unknown> = {};
  try {
    const text = window.localStorage.getItem(PREFS_KEY);
    const parsed: unknown = text ? JSON.parse(text) : {};
    if (parsed && typeof parsed === "object") raw = parsed as Record<string, unknown>;
  } catch {
    raw = {};
  }
  const split = typeof raw.evidenceSplit === "number" && Number.isFinite(raw.evidenceSplit) ? raw.evidenceSplit : DEFAULT_PREFS.evidenceSplit;
  return {
    theme: pick(raw.theme, ["system", "dark", "light"] as const, DEFAULT_PREFS.theme),
    motion: pick(raw.motion, ["system", "reduced", "full"] as const, DEFAULT_PREFS.motion),
    density: pick(raw.density, ["comfortable", "compact"] as const, DEFAULT_PREFS.density),
    graphMode: pick(raw.graphMode, ["2d", "3d"] as const, DEFAULT_PREFS.graphMode),
    evidenceSplit: Math.min(SPLIT_MAX, Math.max(SPLIT_MIN, Math.round(split))),
    navCollapsed: raw.navCollapsed === true,
    present: raw.present === true,
    tourSeen: raw.tourSeen === true,
  };
}

function writePrefs(prefs: Prefs): void {
  try {
    window.localStorage.setItem(PREFS_KEY, JSON.stringify(prefs));
  } catch {
    /* storage unavailable: preferences last for this tab only */
  }
}

const media = (query: string): MediaQueryList | null => (typeof window.matchMedia === "function" ? window.matchMedia(query) : null);

export function resolveTheme(pref: ThemePref): "dark" | "light" {
  if (pref !== "system") return pref;
  return media("(prefers-color-scheme: light)")?.matches ? "light" : "dark";
}
export function resolveMotion(pref: MotionPref): "reduced" | "full" {
  if (pref !== "system") return pref;
  return media("(prefers-reduced-motion: reduce)")?.matches ? "reduced" : "full";
}

/** Applied before the first render (main.tsx) and on every change, so the page never flashes the other theme. */
export function applyPrefs(prefs: Prefs): void {
  const root = document.documentElement;
  const theme = resolveTheme(prefs.theme);
  root.dataset.theme = theme;
  root.dataset.motion = resolveMotion(prefs.motion);
  root.dataset.density = prefs.density;
  root.dataset.present = prefs.present ? "on" : "off";
  root.style.colorScheme = theme;
  document.querySelector('meta[name="color-scheme"]')?.setAttribute("content", theme);
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", theme === "light" ? "#f2f4f7" : "#0a0f15");
}

/** True when motion should be skipped right now (OS setting or the in-app preference). */
export function motionReduced(): boolean {
  return document.documentElement.dataset.motion === "reduced";
}

interface Ctx {
  prefs: Prefs;
  set: <K extends keyof Prefs>(key: K, value: Prefs[K]) => void;
  reset: () => void;
  theme: "dark" | "light";
}

const PrefsContext = createContext<Ctx | null>(null);

export function PrefsProvider({ children }: { children: ReactNode }) {
  const [prefs, setPrefs] = useState<Prefs>(readPrefs);
  const [systemTick, setSystemTick] = useState(0);

  useEffect(() => {
    applyPrefs(prefs);
    writePrefs(prefs);
  }, [prefs, systemTick]);

  useEffect(() => {
    const queries = [media("(prefers-color-scheme: light)"), media("(prefers-reduced-motion: reduce)")];
    const on = () => setSystemTick((n) => n + 1);
    queries.forEach((q) => q?.addEventListener("change", on));
    return () => queries.forEach((q) => q?.removeEventListener("change", on));
  }, []);

  const set = useCallback(<K extends keyof Prefs>(key: K, value: Prefs[K]) => {
    setPrefs((current) => (current[key] === value ? current : { ...current, [key]: value }));
  }, []);
  const reset = useCallback(() => setPrefs({ ...DEFAULT_PREFS, tourSeen: true }), []);
  // systemTick is part of the value so "system" consumers re-render when the OS theme changes
  const theme = useMemo(() => resolveTheme(prefs.theme), [prefs.theme, systemTick]); // eslint-disable-line react-hooks/exhaustive-deps

  return <PrefsContext.Provider value={{ prefs, set, reset, theme }}>{children}</PrefsContext.Provider>;
}

export function usePrefs(): Ctx {
  const ctx = useContext(PrefsContext);
  if (!ctx) throw new Error("PrefsProvider is missing");
  return ctx;
}
