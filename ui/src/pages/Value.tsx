import { useState } from "react";
import { RunScreen } from "../components";
import { Icon } from "../icons";
import { fmtNum } from "../labels";
import type { Counts } from "../types";

interface NumField { key: string; label: string; unit: string; hint: string }

const FIELDS: NumField[] = [
  { key: "rate", label: "Стоимость часа работы", unit: "у. е./ч", hint: "Условная ставка; подставьте свою." },
  { key: "hours_req", label: "Часов на исправление дефекта на этапе требований", unit: "ч", hint: "Правка текста и согласование." },
  { key: "hours_test", label: "Часов на исправление дефекта, найденного в тестировании", unit: "ч", hint: "Доработка, повторное тестирование." },
  { key: "hours_prod", label: "Часов на исправление дефекта, найденного в эксплуатации", unit: "ч", hint: "Исправление, выпуск, разбор последствий." },
  { key: "share_test", label: "Доля дефектов, которые без проверки нашлись бы в тестировании", unit: "%", hint: "Остальные нашлись бы в эксплуатации." },
  { key: "docs_month", label: "Документов в месяц, похожих на выбранный прогон", unit: "шт.", hint: "Допущение: в каждом такой же набор дефектов." },
];
const DEFAULTS: Record<string, string> = { rate: "5000", hours_req: "1", hours_test: "8", hours_prod: "40", share_test: "70", docs_month: "4" };

function num(s: string): number {
  const n = Number(s.replace(",", "."));
  return Number.isFinite(n) && n >= 0 ? n : 0;
}

function Calculator({ counts, runId }: { counts: Counts; runId: string }) {
  const [vals, setVals] = useState<Record<string, string>>(DEFAULTS);
  const [withCand, setWithCand] = useState(false);
  const [withQ, setWithQ] = useState(false);

  const share = Math.min(100, num(vals.share_test)) / 100;
  const items = counts.confirmed + (withCand ? counts.unverified : 0) + (withQ ? counts.questions : 0);
  const perItem = num(vals.rate) * (share * num(vals.hours_test) + (1 - share) * num(vals.hours_prod) - num(vals.hours_req));
  const perDoc = items * perItem;
  const perMonth = perDoc * num(vals.docs_month);
  const early = num(vals.rate) * num(vals.hours_req);
  const late = num(vals.rate) * (share * num(vals.hours_test) + (1 - share) * num(vals.hours_prod));
  const cmpMax = Math.max(early, late);
  const isDefault = (key: string) => vals[key] === DEFAULTS[key];
  const allDefault = FIELDS.every((f) => isDefault(f.key));

  return (
    <>
      <div className="alert warn" role="note"><strong>Иллюстративные допущения, не измерения.</strong> Все значения в полях ниже — условные примеры, которые вы заменяете на свои. Результат — не прогноз и не измеренная экономия.</div>
      <div className="grid cols-2">
        <section className="card" aria-label="Допущения">
          <h2>Допущения <span className="badge warn">иллюстративные</span></h2>
          {FIELDS.map((f) => (
            <label className="field" key={f.key}>
              <span>{f.label}, {f.unit}</span>
              <input type="number" min="0" step="any" inputMode="decimal" value={vals[f.key]} data-testid={"value-" + f.key}
                onChange={(e) => setVals({ ...vals, [f.key]: e.target.value })} />
              <span className="muted small">{f.hint} {isDefault(f.key) ? "Пример по умолчанию, не измерение." : "Ваше допущение, не измерение."}</span>
            </label>
          ))}
          <p className="muted small">Доля дефектов в эксплуатации: {fmtNum(Math.round((1 - share) * 1000) / 10)} % (остаток от доли тестирования).</p>
        </section>
        <section className="card" aria-label="Данные прогона">
          <h2>Из выбранного прогона <span className="badge cur">измерено</span></h2>
          <p className="muted small">Прогон {runId}. Эти числа берутся из результата анализа.</p>
          <dl className="kv">
            <dt>Подтверждённых дефектов</dt><dd className="num" data-testid="value-confirmed">{fmtNum(counts.confirmed)}</dd>
            <dt>Кандидатов, не подтверждены</dt><dd className="num" data-testid="value-unverified">{fmtNum(counts.unverified)}</dd>
            <dt>Вопросов владельцу</dt><dd className="num">{fmtNum(counts.questions)}</dd>
          </dl>
          <label className="check">
            <input type="checkbox" checked={withCand} onChange={(e) => setWithCand(e.target.checked)} data-testid="value-include_unverified" />
            <span>Учитывать кандидатов, не подтверждённых проверкой (по умолчанию выключено)</span>
          </label>
          <label className="check">
            <input type="checkbox" checked={withQ} onChange={(e) => setWithQ(e.target.checked)} data-testid="value-include_questions" />
            <span>Учитывать вопросы владельцу как потенциальные дефекты</span>
          </label>
          {counts.confirmed === 0 && !withCand ? (
            <p className="alert warn small">В этом прогоне нет подтверждённых дефектов, поэтому результат без кандидатов равен нулю.</p>
          ) : null}
        </section>
      </div>
      <section className="card result" data-testid="value-result" aria-live="polite">
        <h2>Расчёт <span className="badge warn">иллюстрация</span></h2>
        {allDefault ? (
          <p className="alert warn small" data-testid="value-defaults-note">
            Расчёт выполнен на значениях-примерах по умолчанию. Замените их своими данными, иначе результат описывает только пример.
          </p>
        ) : null}
        <dl className="kv cols">
          <dt>Учтено замечаний</dt><dd className="num" data-testid="value-items">{fmtNum(items)}</dd>
          <dt>Разница на одно замечание</dt><dd className="num">{fmtNum(Math.round(perItem))} у. е.</dd>
          <dt>На один документ</dt><dd className="num big" data-testid="value-per-doc">{fmtNum(Math.round(perDoc))} у. е.</dd>
          <dt>В месяц</dt><dd className="num big" data-testid="value-per-month">{fmtNum(Math.round(perMonth))} у. е.</dd>
        </dl>
        <h3>Из чего состоит результат</h3>
        <ul className="plain small provenance-list">
          <li><span className="tag-measured"><Icon name="check" size={12} />измерено</span> число учтённых замечаний ({fmtNum(items)}) — из результата прогона {runId}.</li>
          <li><span className="tag-assumed"><Icon name="alert" size={12} />допущение</span> ставка, часы на исправление, доля тестирования и число документов — поля выше{allDefault ? " (сейчас значения-примеры по умолчанию)" : ""}.</li>
        </ul>
        <h3>Стоимость исправления одного замечания <span className="tag-assumed"><Icon name="alert" size={12} />допущение</span></h3>
        <div className="cmp-bars" data-testid="value-compare" role="img"
          aria-label={"По вашим допущениям: на этапе требований " + fmtNum(Math.round(early)) + " у. е., позже в среднем " + fmtNum(Math.round(late)) + " у. е."}>
          {[{ k: "early", label: "На этапе требований", v: early, c: "var(--ok)" }, { k: "late", label: "Позже (взвешенно: тестирование и эксплуатация)", v: late, c: "var(--warn)" }].map((b) => (
            <div key={b.k}>
              <div className="small soft">{b.label}</div>
              <div className="cmp-bar">
                <div className="track"><div className="fill" style={{ width: (cmpMax > 0 ? (b.v / cmpMax) * 100 : 0) + "%", backgroundColor: b.c }} /></div>
                <span className="num small">{fmtNum(Math.round(b.v))} у. е.</span>
              </div>
            </div>
          ))}
        </div>
        <p className="muted small">График построен только из ваших допущений и не является измерением.</p>
        <h3>Формула</h3>
        <p className="formula">
          Разница на замечание = ставка × (доля тестирования × часы в тестировании + (1 − доля тестирования) × часы в эксплуатации − часы на этапе требований).
          На документ = число учтённых замечаний × разница на замечание. В месяц = на документ × документов в месяц.
        </p>
        <p className="muted small">Отрицательное значение означает, что при таких допущениях раннее исправление не дешевле позднего.</p>
      </section>
      <Labour />
    </>
  );
}

const LABOUR_FIELDS: NumField[] = [
  { key: "n", label: "N — документов в месяц", unit: "шт.", hint: "Сколько документов с требованиями проверяется за месяц." },
  { key: "t_manual", label: "Tручн — ручная проверка одного документа", unit: "мин", hint: "Время аналитика без инструмента." },
  { key: "t_assisted", label: "Tс ИИ — проверка одного документа с отчётом", unit: "мин", hint: "Время аналитика на разбор отчёта и правки." },
  { key: "r", label: "R — стоимость часа работы", unit: "у. е./ч", hint: "Условная ставка; подставьте свою." },
  { key: "c_ai", label: "Cии — стоимость одного запуска анализа", unit: "у. е.", hint: "Плата за обращение к модели на один документ." },
  { key: "c_fixed", label: "Cпост — постоянные расходы в месяц", unit: "у. е.", hint: "Сопровождение, инфраструктура." },
];
const LABOUR_DEFAULTS: Record<string, string> = { n: "20", t_manual: "120", t_assisted: "45", r: "5000", c_ai: "250", c_fixed: "0" };

/** Labour savings: every input is an assumption typed by the user; nothing here is measured. */
export function labour(v: Record<string, string>) {
  const hoursSaved = (num(v.n) * (num(v.t_manual) - num(v.t_assisted))) / 60;
  const gross = hoursSaved * num(v.r);
  const costs = num(v.n) * num(v.c_ai) + num(v.c_fixed);
  const net = gross - costs;
  return { hoursSaved, gross, costs, net, annual: net * 12, roi: costs > 0 ? (net / costs) * 100 : null };
}

function Labour() {
  const [vals, setVals] = useState<Record<string, string>>(LABOUR_DEFAULTS);
  const x = labour(vals);
  const allDefault = LABOUR_FIELDS.every((f) => vals[f.key] === LABOUR_DEFAULTS[f.key]);
  const money = (n: number) => fmtNum(Math.round(n)) + " у. е.";
  return (
    <div className="grid cols-2" data-testid="labour">
      <section className="card" aria-label="Допущения для расчёта трудозатрат">
        <h2>Экономия трудозатрат: допущения <span className="badge warn">иллюстративные</span></h2>
        <p className="muted small">Все значения — условные примеры, не измерения. Замените их своими данными.</p>
        {LABOUR_FIELDS.map((f) => (
          <label className="field" key={f.key}>
            <span>{f.label}, {f.unit}</span>
            <input type="number" min="0" step="any" inputMode="decimal" value={vals[f.key]} data-testid={"labour-" + f.key}
              onChange={(e) => setVals({ ...vals, [f.key]: e.target.value })} />
            <span className="muted small">{f.hint} {vals[f.key] === LABOUR_DEFAULTS[f.key] ? "Пример по умолчанию, не измерение." : "Ваше допущение, не измерение."}</span>
          </label>
        ))}
        <p className="muted small">Пустое, отрицательное или нечисловое значение считается нулём.</p>
      </section>
      <section className="card result" data-testid="labour-result" aria-live="polite">
        <h2>Экономия трудозатрат: расчёт <span className="badge warn">иллюстрация</span></h2>
        {allDefault ? (
          <p className="alert warn small" data-testid="labour-defaults-note">
            Расчёт выполнен на значениях-примерах по умолчанию и описывает только пример.
          </p>
        ) : null}
        <dl className="kv">
          <dt>Сэкономлено часов в месяц</dt><dd className="num" data-testid="labour-hours">{fmtNum(Math.round(x.hoursSaved * 10) / 10)} ч</dd>
          <dt>Валовая экономия в месяц</dt><dd className="num" data-testid="labour-gross">{money(x.gross)}</dd>
          <dt>Операционные расходы в месяц</dt><dd className="num" data-testid="labour-costs">{money(x.costs)}</dd>
          <dt>Чистый эффект в месяц</dt><dd className="num big" data-testid="labour-net">{money(x.net)}</dd>
          <dt>Чистый эффект в год</dt><dd className="num big" data-testid="labour-annual">{money(x.annual)}</dd>
          <dt>ROI</dt><dd className="num" data-testid="labour-roi">{x.roi === null ? "не определён: расходы равны нулю" : fmtNum(Math.round(x.roi)) + " %"}</dd>
        </dl>
        {x.hoursSaved < 0 ? (
          <p className="alert warn small" data-testid="labour-negative">При таких допущениях проверка с отчётом занимает больше времени, чем ручная: экономии нет.</p>
        ) : null}
        <h3>Формулы</h3>
        <p className="formula">
          Сэкономлено часов = N × (Tручн − Tс ИИ) / 60. Валовая экономия = сэкономлено часов × R.
          Операционные расходы = N × Cии + Cпост. Чистый эффект = валовая экономия − операционные расходы.
          В год = чистый эффект × 12. ROI = чистый эффект / операционные расходы × 100 % (только когда расходы больше нуля).
        </p>
        <p className="muted small">Отрицательный чистый эффект означает, что при таких допущениях расходы превышают экономию. Расчёт не использует данные прогона и не является прогнозом.</p>
      </section>
    </div>
  );
}

export function Value() {
  return (
    <RunScreen title="Бизнес-эффект" subtitle="Калькулятор с вашими допущениями: числа прогона измерены, остальное — иллюстрация">
      {(d) => (d.meta.counts ? <Calculator counts={d.meta.counts} runId={d.meta.id} /> : null)}
    </RunScreen>
  );
}
