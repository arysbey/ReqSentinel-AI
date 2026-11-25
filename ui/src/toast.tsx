import { createContext, useCallback, useContext, useRef, useState, type ReactNode } from "react";
import { Icon } from "./icons";

type Tone = "ok" | "info" | "warn" | "crit";
interface Toast { id: number; tone: Tone; text: string; leaving: boolean }
interface Ctx { notify: (text: string, tone?: Tone) => void }

const ToastContext = createContext<Ctx | null>(null);
const LIFETIME_MS = 3800;
const ICON: Record<Tone, string> = { ok: "check", info: "info", warn: "alert", crit: "alert" };

/** Short, polite notifications (copied, saved, switched). Errors stay on the page as alerts, not as toasts. */
export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const next = useRef(1);

  const dismiss = useCallback((id: number) => {
    setToasts((all) => all.map((t) => (t.id === id ? { ...t, leaving: true } : t)));
    window.setTimeout(() => setToasts((all) => all.filter((t) => t.id !== id)), 220);
  }, []);

  const notify = useCallback((text: string, tone: Tone = "ok") => {
    const id = next.current++;
    setToasts((all) => [...all.slice(-2), { id, tone, text, leaving: false }]);
    window.setTimeout(() => dismiss(id), LIFETIME_MS);
  }, [dismiss]);

  return (
    <ToastContext.Provider value={{ notify }}>
      {children}
      <div className="toasts" role="status" aria-live="polite" aria-atomic="false" data-testid="toasts">
        {toasts.map((t) => (
          <div key={t.id} className={"toast t-" + t.tone + (t.leaving ? " leaving" : "")}>
            <Icon name={ICON[t.tone]} size={16} />
            <span>{t.text}</span>
            <button type="button" className="toast-x" aria-label="Закрыть уведомление" onClick={() => dismiss(t.id)}>
              <Icon name="close" size={14} />
            </button>
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}

export function useToast(): Ctx {
  const ctx = useContext(ToastContext);
  if (!ctx) throw new Error("ToastProvider is missing");
  return ctx;
}

/** Clipboard write with a fallback for browsers that refuse the async API. */
export async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    /* fall through to the legacy path */
  }
  try {
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand("copy");
    area.remove();
    return ok;
  } catch {
    return false;
  }
}
