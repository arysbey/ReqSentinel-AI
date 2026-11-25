export interface NavItem { key: string; path: string; label: string; icon: string; group: string; hint: string }

export const NAV_GROUPS = ["Обзор", "Анализ", "Результаты", "Операции"] as const;

export const NAV: NavItem[] = [
  { key: "home", path: "/", label: "Командный центр", icon: "home", group: "Обзор", hint: "Итог анализа текущего документа" },
  { key: "studio", path: "/studio", label: "Документы", icon: "doc", group: "Анализ", hint: "Загрузка документа и запуск анализа" },
  { key: "requirements", path: "/requirements", label: "Требования", icon: "list", group: "Анализ", hint: "Требования, критерии и замечания" },
  { key: "evidence", path: "/evidence", label: "Доказательства", icon: "search", group: "Анализ", hint: "Замечание и цитаты в исходном документе" },
  { key: "graph", path: "/graph", label: "Граф конфликтов", icon: "graph", group: "Анализ", hint: "Связи между требованиями, 2D и 3D" },
  { key: "decisions", path: "/decisions", label: "Очередь решений", icon: "question", group: "Анализ", hint: "Вопросы владельцу требований" },
  { key: "reports", path: "/reports", label: "Отчёты", icon: "report", group: "Результаты", hint: "Вывод и выгрузка MD, JSON, HTML, PDF" },
  { key: "benchmark", path: "/benchmark", label: "Оценка качества", icon: "bench", group: "Результаты", hint: "Точность на отложенном наборе" },
  { key: "value", path: "/value", label: "Бизнес-эффект", icon: "coin", group: "Результаты", hint: "Калькулятор с явными допущениями" },
  { key: "monitor", path: "/monitor", label: "Монитор прогона", icon: "pulse", group: "Операции", hint: "Этапы конвейера, паспорт и расход" },
];

export const navByPath = (path: string): NavItem => NAV.find((n) => n.path === path) ?? NAV[0];
