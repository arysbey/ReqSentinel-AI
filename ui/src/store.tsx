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
  // The loaded result is kept together with the id it belongs to: after another run is selected, the previous result
  // is never shown under the new selection while the new one loads (stage 5Ж; the cause of a flaky e2e test).
  // The error and the loading flag are tagged the same way, so neither the previous run's error nor a "nothing loaded"
  // state without a spinner is shown for the render between the selection change and the start of the new request.
  const [loaded, setLoaded] = useState<{ id: string; data: RunDetail } | null>(null);
  const [loadingId, setLoadingId] = useState<string | null>(null);
  const [failed, setFailed] = useState<{ id: string; error: ApiError } | null>(null);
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
      setLoaded(null);
      return;
    }
    let alive = true;
    setLoadingId(currentId);
    getJson<RunDetail>("/api/runs/" + encodeURIComponent(currentId))
      .then((d) => alive && (setLoaded({ id: currentId, data: d }), setFailed(null)))
      .catch((e: ApiError) => alive && (setLoaded(null), setFailed({ id: currentId, error: e })))
      .finally(() => alive && setLoadingId(null));
    return () => {
      alive = false;
    };
  }, [currentId, tick]);

  const setCurrentId = useCallback((id: string) => {
    setChosen(id);
    writeStored(id);
  }, []);

  const detail = loaded && loaded.id === currentId ? loaded.data : null;
  const detailError = failed && failed.id === currentId ? failed.error : null;
  // loading also covers the render before the request for a newly selected run has started
  const detailLoading = currentId !== null && (loadingId === currentId || (!detail && !detailError));
  const value: Ctx = { status, statusError, runs, runsLoaded, currentId, setCurrentId, detail, detailLoading, detailError, refresh };
  return <WorkspaceContext.Provider value={value}>{children}</WorkspaceContext.Provider>;
}

export function useWorkspace(): Ctx {
  const ctx = useContext(WorkspaceContext);
  if (!ctx) throw new Error("WorkspaceProvider is missing");
  return ctx;
}

export function useGraph(runId: string | null): { graph: GraphData | null; error: ApiError | null; loading: boolean } {
  // Same rule as the run result: a graph is shown only for the run it was loaded for.
  const [loaded, setLoaded] = useState<{ id: string; data: GraphData } | null>(null);
  const [loadingId, setLoadingId] = useState<string | null>(null);
  const [failed, setFailed] = useState<{ id: string; error: ApiError } | null>(null);
  useEffect(() => {
    if (!runId) {
      setLoaded(null);
      return;
    }
    let alive = true;
    setLoadingId(runId);
    getJson<GraphData>("/api/runs/" + encodeURIComponent(runId) + "/graph")
      .then((g) => alive && (setLoaded({ id: runId, data: g }), setFailed(null)))
      .catch((e: ApiError) => alive && (setLoaded(null), setFailed({ id: runId, error: e })))
      .finally(() => alive && setLoadingId(null));
    return () => {
      alive = false;
    };
  }, [runId]);
  const graph = loaded && loaded.id === runId ? loaded.data : null;
  const error = failed && failed.id === runId ? failed.error : null;
  return { graph, error, loading: runId !== null && (loadingId === runId || (!graph && !error)) };
}
