import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { ApiError, getJson } from "./api";
import type { GraphData, RunCard, RunDetail, StatusInfo } from "./types";

interface Ctx {
  status: StatusInfo | null;
  statusError: ApiError | null;
  runs: RunCard[];
  runsLoaded: boolean;
  currentId: string | null;
  setCurrentId: (id: string) => void;
  detail: RunDetail | null;
  detailLoading: boolean;
  detailError: ApiError | null;
  refresh: () => void;
}

const WorkspaceContext = createContext<Ctx | null>(null);
const STORAGE_KEY = "reqsentinel.currentRun";

function readStored(): string | null {
  try {
    return window.localStorage.getItem(STORAGE_KEY);
  } catch {
    return null;
  }
}
function writeStored(id: string): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, id);
  } catch {
    /* storage unavailable: the choice lives only in this tab */
  }
}

export function WorkspaceProvider({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<StatusInfo | null>(null);
  const [statusError, setStatusError] = useState<ApiError | null>(null);
  const [runs, setRuns] = useState<RunCard[]>([]);
  const [runsLoaded, setRunsLoaded] = useState(false);
  const [chosen, setChosen] = useState<string | null>(readStored);
  const [detail, setDetail] = useState<RunDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<ApiError | null>(null);
  const [tick, setTick] = useState(0);

  const refresh = useCallback(() => setTick((n) => n + 1), []);

  useEffect(() => {
    let alive = true;
    getJson<StatusInfo>("/api/status")
      .then((s) => alive && (setStatus(s), setStatusError(null)))
      .catch((e: ApiError) => alive && setStatusError(e));
    getJson<{ runs: RunCard[] }>("/api/runs")
      .then((r) => alive && (setRuns(r.runs), setRunsLoaded(true)))
      .catch((e: ApiError) => alive && (setStatusError(e), setRunsLoaded(true)));
    return () => {
      alive = false;
    };
  }, [tick]);

  // The list is newest first: the default run is the newest LIVE one, otherwise the newest of any kind.
  const currentId = useMemo(() => {
    const readable = runs.filter((r) => !r.error);
    if (chosen && readable.some((r) => r.id === chosen)) return chosen;
    const live = readable.find((r) => r.mode === "LIVE");
    return (live ?? readable[0])?.id ?? null;
  }, [runs, chosen]);

  useEffect(() => {
    if (!currentId) {
      setDetail(null);
      return;
    }
    let alive = true;
    setDetailLoading(true);
    getJson<RunDetail>("/api/runs/" + encodeURIComponent(currentId))
      .then((d) => alive && (setDetail(d), setDetailError(null)))
      .catch((e: ApiError) => alive && (setDetail(null), setDetailError(e)))
      .finally(() => alive && setDetailLoading(false));
    return () => {
      alive = false;
    };
  }, [currentId, tick]);

  const setCurrentId = useCallback((id: string) => {
    setChosen(id);
    writeStored(id);
  }, []);

  const value: Ctx = { status, statusError, runs, runsLoaded, currentId, setCurrentId, detail, detailLoading, detailError, refresh };
  return <WorkspaceContext.Provider value={value}>{children}</WorkspaceContext.Provider>;
}

export function useWorkspace(): Ctx {
  const ctx = useContext(WorkspaceContext);
  if (!ctx) throw new Error("WorkspaceProvider is missing");
  return ctx;
}

export function useGraph(runId: string | null): { graph: GraphData | null; error: ApiError | null; loading: boolean } {
  const [graph, setGraph] = useState<GraphData | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [loading, setLoading] = useState(false);
  useEffect(() => {
    if (!runId) {
      setGraph(null);
      return;
    }
    let alive = true;
    setLoading(true);
    getJson<GraphData>("/api/runs/" + encodeURIComponent(runId) + "/graph")
      .then((g) => alive && (setGraph(g), setError(null)))
      .catch((e: ApiError) => alive && (setGraph(null), setError(e)))
      .finally(() => alive && setLoading(false));
    return () => {
      alive = false;
    };
  }, [runId]);
  return { graph, error, loading };
}
