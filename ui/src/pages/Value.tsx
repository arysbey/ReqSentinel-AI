import { useState } from "react";
import { RunScreen } from "../components";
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
              <span className="muted small">{f.hint} Пример по умолчанию, не измерение.</span>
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
        <dl className="kv cols">
          <dt>Учтено замечаний</dt><dd className="num" data-testid="value-items">{fmtNum(items)}</dd>
          <dt>Разница на одно замечание</dt><dd className="num">{fmtNum(Math.round(perItem))} у. е.</dd>
          <dt>На один документ</dt><dd className="num big" data-testid="value-per-doc">{fmtNum(Math.round(perDoc))} у. е.</dd>
          <dt>В месяц</dt><dd className="num big" data-testid="value-per-month">{fmtNum(Math.round(perMonth))} у. е.</dd>
        </dl>
        <h3>Формула</h3>
        <p className="formula">
          Разница на замечание = ставка × (доля тестирования × часы в тестировании + (1 − доля тестирования) × часы в эксплуатации − часы на этапе требований).
          На документ = число учтённых замечаний × разница на замечание. В месяц = на документ × документов в месяц.
        </p>
        <p className="muted small">Отрицательное значение означает, что при таких допущениях раннее исправление не дешевле позднего.</p>
      </section>
    </>
  );
}

export function Value() {
  return (
    <RunScreen title="Бизнес-эффект" subtitle="Калькулятор с вашими допущениями: числа прогона измерены, остальное — иллюстрация">
      {(d) => (d.meta.counts ? <Calculator counts={d.meta.counts} runId={d.meta.id} /> : null)}
    </RunScreen>
  );
}
