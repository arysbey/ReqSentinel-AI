import type { ApiErrorBody } from "./types";

export class ApiError extends Error {
  code: string;
  hint: string | null;
  status: number;
  constructor(status: number, body: ApiErrorBody) {
    super(body.message);
    this.status = status;
    this.code = body.code;
    this.hint = body.hint ?? null;
  }
}

async function parse(res: Response): Promise<unknown> {
  const text = await res.text();
  let data: unknown = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = null;
  }
  if (!res.ok) {
    const err = (data as { error?: ApiErrorBody } | null)?.error;
    throw new ApiError(res.status, err ?? { code: "HTTP_" + res.status, message: "Сервер вернул ошибку " + res.status + ".", hint: null });
  }
  return data;
}

async function request(url: string, init?: RequestInit): Promise<unknown> {
  try {
    return await parse(await fetch(url, init));
  } catch (e) {
    if (e instanceof ApiError) throw e;
    throw new ApiError(0, { code: "NETWORK", message: "Нет связи с локальным сервером.", hint: "Проверьте, что запущена команда reqsentinel serve." });
  }
}

const WRITE_HEADERS = { "X-ReqSentinel": "1" };

export function getJson<T>(url: string): Promise<T> {
  return request(url) as Promise<T>;
}

export function postForm<T>(url: string, form: FormData): Promise<T> {
  return request(url, { method: "POST", headers: WRITE_HEADERS, body: form }) as Promise<T>;
}

export function postEmpty<T>(url: string): Promise<T> {
  return request(url, { method: "POST", headers: WRITE_HEADERS }) as Promise<T>;
}

export function del<T>(url: string): Promise<T> {
  return request(url, { method: "DELETE", headers: WRITE_HEADERS }) as Promise<T>;
}

export function errorText(e: unknown): { message: string; hint: string | null } {
  if (e instanceof ApiError) return { message: e.message, hint: e.hint };
  return { message: "Непредвиденная ошибка интерфейса.", hint: null };
}

export function exportUrl(runId: string, fmt: "md" | "json" | "html" | "pdf"): string {
  return "/api/runs/" + encodeURIComponent(runId) + "/export/" + fmt;
}
