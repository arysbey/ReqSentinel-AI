import { useEffect, useRef } from "react";
import { Icon } from "./icons";
import { motionReduced } from "./prefs";
import { navigate } from "./router";

export const TOUR_EVENT = "reqsentinel:tour";
export const startTour = (): void => {
  window.dispatchEvent(new Event(TOUR_EVENT));
};

export interface TourStep { route: string; target: string; fallback: string; title: string; text: string }

/** A short, optional product tour. It only points at real screens; it never starts an analysis or changes data. */
export const TOUR: TourStep[] = [
  { route: "/studio", target: '[data-tour="upload"]', fallback: '[data-testid="nav-studio"]', title: "Загрузка документа",
    text: "Сюда загружается документ с требованиями (.md, .txt, текстовый PDF). Файл разбирается сразу, до запуска анализа: видны блоки, строки и оценка числа запросов к модели." },
  { route: "/", target: '[data-tour="hero"]', fallback: '[data-testid="nav-home"]', title: "Результат анализа",
    text: "Командный центр начинается с документа: вывод о готовности, полнота анализа, подтверждённые дефекты отдельно от непроверенных кандидатов и рекомендуемое действие." },
  { route: "/evidence", target: '[data-tour="inspector"]', fallback: '[data-testid="nav-evidence"]', title: "Проверка доказательств",
    text: "Каждое замечание открывается рядом с исходным текстом. Подсвечены только цитаты, найденные в документе дословно; противоречие указывает оба места." },
  { route: "/graph", target: '[data-tour="graph"]', fallback: '[data-testid="nav-graph"]', title: "Граф конфликтов",
    text: "Связи между требованиями: подтверждённые — сплошные, кандидаты — пунктир. Есть плоский режим и 3D-созвездие; данные одни и те же." },
  { route: "/decisions", target: '[data-tour="queue"]', fallback: '[data-testid="nav-decisions"]', title: "Очередь решений",
    text: "Вопросы, на которые может ответить только владелец требований: почему это важно, варианты и сценарий приёмки." },
  { route: "/reports", target: '[data-tour="export"]', fallback: '[data-testid="nav-reports"]', title: "Выгрузка отчёта",
    text: "Markdown, JSON, HTML и PDF строятся из одного сохранённого результата. Паспорт прогона и режим (LIVE, REPLAY, MOCK) есть в каждом файле." },
  { route: "/", target: '[data-tour="search"]', fallback: '[data-tour="search"]', title: "Быстрый переход",
    text: "Ctrl + K открывает поиск по экранам, требованиям, замечаниям и прогонам. Тема, движение и плотность — в настройках интерфейса." },
];

export function Tour({ step, onStep, onClose }: { step: number; onStep: (n: number) => void; onClose: () => void }) {
  const card = useRef<HTMLDivElement>(null);
  const current = TOUR[step];

  useEffect(() => {
    navigate(current.route);
    let el: Element | null = null;
    const timer = window.setTimeout(() => {
      el = document.querySelector(current.target) ?? document.querySelector(current.fallback);
      if (el) {
        el.setAttribute("data-tour-active", "true");
        el.scrollIntoView({ block: "center", behavior: motionReduced() ? "auto" : "smooth" });
      }
      card.current?.focus();
    }, 260);
    return () => {
      window.clearTimeout(timer);
      el?.removeAttribute("data-tour-active");
      document.querySelectorAll('[data-tour-active="true"]').forEach((node) => node.removeAttribute("data-tour-active"));
    };
  }, [current]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);

  const last = step === TOUR.length - 1;
  return (
    <div className="tour-card" role="dialog" aria-modal="false" aria-labelledby="tour-title" tabIndex={-1} ref={card} data-testid="tour">
      <div className="row">
        <span className="overline">Обзор продукта · шаг {step + 1} из {TOUR.length}</span>
        <span className="spacer" />
        <button type="button" className="btn ghost sm icon-only" aria-label="Закрыть обзор" onClick={onClose} data-testid="tour-close"><Icon name="close" size={16} /></button>
      </div>
      <h2 id="tour-title">{current.title}</h2>
      <p className="soft small">{current.text}</p>
      <div className="tour-progress" aria-hidden="true">{TOUR.map((_, i) => <i key={i} className={i <= step ? "on" : ""} />)}</div>
      <div className="actions">
        <button type="button" className="btn ghost sm" onClick={onClose}>Пропустить</button>
        <span className="spacer" />
        <button type="button" className="btn sm" disabled={step === 0} onClick={() => onStep(step - 1)}><Icon name="prev" size={15} />Назад</button>
        <button type="button" className="btn primary sm" onClick={() => (last ? onClose() : onStep(step + 1))} data-testid="tour-next">
          {last ? "Готово" : "Далее"}{last ? null : <Icon name="next" size={15} />}
        </button>
      </div>
    </div>
  );
}
