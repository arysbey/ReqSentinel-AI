import { useEffect, useState } from "react";

export interface Route { path: string; params: URLSearchParams }

function read(): Route {
  const raw = window.location.hash.replace(/^#/, "") || "/";
  const [path, query] = raw.split("?");
  return { path: path || "/", params: new URLSearchParams(query ?? "") };
}

export function useRoute(): Route {
  const [route, setRoute] = useState<Route>(read);
  useEffect(() => {
    const on = () => setRoute(read());
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return route;
}

export function href(path: string, params?: Record<string, string>): string {
  const q = params ? new URLSearchParams(params).toString() : "";
  return "#" + path + (q ? "?" + q : "");
}

export function navigate(path: string, params?: Record<string, string>): void {
  window.location.hash = href(path, params).slice(1);
}
