import { Fragment, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { AssuranceTag, CategoryTag, Empty, RunScreen, SeverityTag } from "../components";
import { FINDING_TYPE_LABEL, KIND_LABEL, criterionLabel } from "../labels";
import { href, navigate, useRoute } from "../router";
import type { Block, Evidence as Ev, Finding, RunData } from "../types";

const VERDICT_RU: Record<string, string> = {
  SUPPORTED: "подтверждено",
  CONTRADICTED_BY_SOURCE: "опровергнуто источником",
  INSUFFICIENT_EVIDENCE: "доказательств недостаточно",
  REQUIRES_CLARIFICATION: "требуется уточнение у владельца",
  DUPLICATE: "дубликат",
  NOT_CHECKED: "семантическая проверка не выполнялась",
};
const METHOD_RU: Record<string, string> = { llm_critic: "независимый критик (LLM)", rule: "детерминированное правило", arithmetic: "арифметическая проверка", not_run: "не запускалась" };

interface Loc { n: number; blockId: string; quote: string; location: string; start: number; end: number }

function fKey(f: Finding): string {
  return f.id || f.candidate_id;
}

function locationsOf(evidence: Ev[], blocks: Map<string, Block>): Loc[] {
  const out: Loc[] = [];
  for (const e of evidence) {
    if (!e.verified || !e.span) continue;
    const block = blocks.get(e.span.block_id);
    const idx = block ? block.text.indexOf(e.span.quote) : -1;
    out.push({
      n: out.length + 1, blockId: e.span.block_id, quote: e.span.quote, location: e.span.location,
      start: idx, end: idx >= 0 ? idx + e.span.quote.length : -1,
    });
  }
  return out;
}

function BlockText({ block, locs, current }: { block: Block; locs: Loc[]; current: number }) {
  const marks = locs.filter((l) => l.start >= 0).sort((a, b) => a.start - b.start);
  const parts: ReactNode[] = [];
  let pos = 0;
  for (const m of marks) {
    if (m.start < pos) continue; // overlapping second quote in the same block: left unhighlighted, listed below
    if (m.start > pos) parts.push(<Fragment key={"t" + pos}>{block.text.slice(pos, m.start)}</Fragment>);
    parts.push(
      <mark key={"m" + m.n} data-testid="evidence-mark" data-loc={m.n} className={m.n === current ? "current" : ""}>
        {block.text.slice(m.start, m.end)}
        <sup className="locno">{m.n}</sup>
      </mark>,
    );
    pos = m.end;
  }
  parts.push(<Fragment key="rest">{block.text.slice(pos)}</Fragment>);
  const unmatched = locs.filter((l) => l.start < 0);
  return (
    <>
      {parts}
      {unmatched.map((l) => (
        <blockquote key={l.n} className="nomatch">Место {l.n}, цитата без подсветки (в тексте блока не найдена): «{l.quote}»</blockquote>
      ))}
    </>
  );
}

function DocViewer({ blocks, locs, current }: { blocks: Block[]; locs: Loc[]; current: number }) {
  const pane = useRef<HTMLDivElement>(null);
  const byBlock = useMemo(() => {
    const m = new Map<string, Loc[]>();
    for (const l of locs) m.set(l.blockId, [...(m.get(l.blockId) ?? []), l]);
    return m;
  }, [locs]);

  useEffect(() => {
    const target = locs.find((l) => l.n === current);
    if (!target || !pane.current) return;
    const el = pane.current.querySelector<HTMLElement>('[data-block="' + CSS.escape(target.blockId) + '"]');
    if (el) pane.current.scrollTo({ top: Math.max(0, el.offsetTop - pane.current.clientHeight / 3), behavior: "auto" });
  }, [current, locs]);

  return (
    <div className="doc" ref={pane} data-testid="doc-viewer" tabIndex={0} aria-label="Исходный документ">
      {blocks.map((b) => {
        const here = byBlock.get(b.id) ?? [];
        return (
          <div key={b.id} data-block={b.id} className={"blk k-" + b.kind + (here.length ? " hit" : "")}>
            <span className="gutter" aria-hidden="true">
              {b.page !== null ? <>{b.page}<span className="sep">:</span></> : null}
              {b.line_start ?? ""}
            </span>
            <div className={b.kind === "heading" ? "h h" + Math.min(b.level ?? 2, 4) : "txt"}>
              {b.marker ? <span className="marker">{b.marker} </span> : null}
              <BlockText block={b} locs={here} current={current} />
            </div>
          </div>
        );
      })}
    </div>
  );
}

function FindingCard({ f, run, rejected }: { f: Finding; run: RunData; rejected: boolean }) {
  const reqs = new Map(run.requirements.map((r) => [r.id, r]));
  const unverifiedEv = f.evidence.filter((e) => !e.verified || !e.span);
  return (
    <article className={"card finding a-" + f.assurance} data-testid={"finding-" + fKey(f)}>
      <div className="badges">
        <span className="badge muted">{fKey(f)}</span>
<CategoryTag value={f.category} />
        <SeverityTag value={f.severity} />
        <AssuranceTag value={f.assurance} full />
      </div>
      {f.assurance === "unverified" ? (
        <div className="alert warn small">Кандидат, не подтверждён: цитаты найдены в источнике, но смысловая проверка не выполнялась.</div>
      ) : null}
      {rejected ? <div className="alert crit small">Отклонённый кандидат: дефектом не считается.</div> : null}
      <h2>{f.title}</h2>
      <dl className="kv">
        <dt>Тип</dt><dd>{FINDING_TYPE_LABEL[f.type] ?? f.type}</dd>
        <dt>Критерий</dt><dd>{criterionLabel(f.criterion)}</dd>
        <dt>Область</dt><dd>{f.scope === "set" ? "набор требований" : "одно требование"}</dd>
        {f.severity_basis ? <><dt>Основание серьёзности</dt><dd>{f.severity_basis}</dd></> : null}
        {f.found_by || f.rule_id ? <><dt>Найдено</dt><dd>{f.origin === "rule" ? "правилом " + (f.rule_id ?? "") : "моделью"}{f.found_by ? " · " + f.found_by : ""}</dd></> : null}
      </dl>
      <h3>Пояснение</h3>
      <p>{f.explanation}</p>
      {f.impact ? <><h3>Влияние</h3><p>{f.impact}</p></> : null}
      {f.suggestion ? <><h3>Предложение</h3><p>{f.suggestion}</p></> : null}
      {f.inspected_scope ? <><h3>Где искали</h3><p>{f.inspected_scope}</p></> : null}
      <h3>Семантическая проверка</h3>
      {f.semantic ? (
        <p data-testid="semantic">
          <strong>{VERDICT_RU[f.semantic.verdict] ?? f.semantic.verdict}</strong> · метод: {METHOD_RU[f.semantic.method] ?? f.semantic.method}
          {f.semantic.reasoning ? <span className="block">{f.semantic.reasoning}</span> : null}
        </p>
      ) : (
        <p className="muted" data-testid="semantic">Семантическая проверка не выполнялась.</p>
      )}
      {f.verification_notes.length ? (
        <>
          <h3>Заметки проверки цитат</h3>
          <ul className="plain small">{f.verification_notes.map((n, i) => <li key={i}>{n}</li>)}</ul>
        </>
      ) : null}
      {unverifiedEv.length ? (
        <>
          <h3>Цитаты, не найденные в источнике</h3>
          <ul className="plain small">
            {unverifiedEv.map((e, i) => (
              <li key={i}>
                <span className="muted">Заявлено моделью (в источнике не подтверждено, в отчёт не попадает как цитата):</span> «{e.claimed_quote}»
                {e.reason ? <div className="muted">{e.reason}</div> : null}
              </li>
            ))}
          </ul>
        </>
      ) : null}
      <h3>Связанные требования</h3>
      {f.requirement_ids.length === 0 ? <p className="muted small">Не привязано к конкретному требованию.</p> : (
        <ul className="plain">
          {f.requirement_ids.map((id) => (
            <li key={id}>
              <a href={href("/evidence", { r: id })}>{id}{reqs.get(id)?.original_id ? " (" + reqs.get(id)?.original_id + ")" : ""}</a>
              <span className="muted small"> {reqs.get(id)?.statement.slice(0, 140) ?? "требование не найдено в прогоне"}</span>
            </li>
          ))}
        </ul>
      )}
    </article>
  );
}

function Inspector({ run }: { run: RunData }) {
  const route = useRoute();
  const fParam = route.params.get("f");
  const rParam = route.params.get("r");
  const view = route.params.get("v") === "rejected" ? "rejected" : "published";
  const blocks = useMemo(() => new Map(run.document.blocks.map((b) => [b.id, b])), [run]);
  const list = view === "rejected" ? run.rejected_findings : run.findings;

  const finding = fParam ? list.find((f) => fKey(f) === fParam) ?? run.findings.find((f) => fKey(f) === fParam) : undefined;
  const requirement = !finding && rParam ? run.requirements.find((r) => r.id === rParam) : undefined;
  const isRejected = !!finding && !run.findings.some((f) => f === finding);

  const locs = useMemo<Loc[]>(() => {
    if (finding) return locationsOf(finding.evidence, blocks);
    if (requirement) {
      return requirement.spans.map((s, i) => {
        const b = blocks.get(s.block_id);
        const idx = b ? b.text.indexOf(s.quote) : -1;
        return { n: i + 1, blockId: s.block_id, quote: s.quote, location: s.location, start: idx, end: idx >= 0 ? idx + s.quote.length : -1 };
      });
    }
    return [];
  }, [finding, requirement, blocks]);

  const [current, setCurrent] = useState(1);
  useEffect(() => setCurrent(1), [finding, requirement]);

  const step = (d: number) => setCurrent((c) => ((c - 1 + d + locs.length) % locs.length) + 1);
  const linked = requirement ? run.findings.filter((f) => f.requirement_ids.includes(requirement.id)) : [];

  return (
    <>
      <div className="seg" role="tablist" aria-label="Вид списка замечаний">
        <a role="tab" aria-selected={view === "published"} className={view === "published" ? "on" : ""} href={href("/evidence")} data-testid="view-published">
          Опубликованные замечания ({run.findings.length})
        </a>
        <a role="tab" aria-selected={view === "rejected"} className={view === "rejected" ? "on" : ""} href={href("/evidence", { v: "rejected" })} data-testid="view-rejected">
          Отклонённые кандидаты ({run.rejected_findings.length})
        </a>
      </div>
      <div className="picker">
        <label>
          <span className="muted small">{view === "rejected" ? "Отклонённый кандидат" : "Замечание"}</span>
          <select
            data-testid="evidence-select"
            value={finding ? fKey(finding) : ""}
            onChange={(e) => e.target.value && navigate("/evidence", view === "rejected" ? { v: "rejected", f: e.target.value } : { f: e.target.value })}
          >
            <option value="">— выберите —</option>
            {list.map((f) => <option key={fKey(f)} value={fKey(f)}>{fKey(f)} · {f.title.slice(0, 80)}</option>)}
          </select>
        </label>
      </div>
      {view === "rejected" ? (
        <div className="alert warn small">Отклонённые кандидаты показаны для прозрачности. Они не являются дефектами и не входят в счётчики.</div>
      ) : null}
      {list.length === 0 ? <Empty title={view === "rejected" ? "Отклонённых кандидатов нет" : "Опубликованных замечаний нет"} /> : null}
      {!finding && !requirement ? (
        <Empty title="Выберите замечание или требование">Откройте замечание из списка выше или требование на экране «Требования».</Empty>
      ) : (
        <div className="split">
          <div className="left">
            {finding ? <FindingCard f={finding} run={run} rejected={isRejected} /> : null}
            {requirement ? (
              <article className="card" data-testid={"requirement-" + requirement.id}>
                <div className="badges"><span className="badge muted">{requirement.id}</span><span className="badge muted">{KIND_LABEL[requirement.kind] ?? requirement.kind}</span></div>
                <h2>{requirement.original_id ? requirement.original_id + " · " : ""}Требование</h2>
                <p>{requirement.statement}</p>
                <h3>Замечания к требованию</h3>
                {linked.length === 0 ? <p className="muted">Опубликованных замечаний нет.</p> : (
                  <ul className="plain">
                    {linked.map((f) => (
                      <li key={fKey(f)}>
                        <a href={href("/evidence", { f: fKey(f) })}>{fKey(f)} · {f.title}</a> <SeverityTag value={f.severity} /> <AssuranceTag value={f.assurance} />
                      </li>
                    ))}
                  </ul>
                )}
              </article>
            ) : null}
          </div>
          <div className="right">
            <div className="evnav" data-testid="evidence-nav">
              <strong>Источник</strong>
              {locs.length > 0 ? (
                <>
                  <span className="muted small num" data-testid="evidence-pos">Место {current} из {locs.length}: {locs[current - 1]?.location}</span>
                  <button type="button" className="btn" data-testid="evidence-prev" onClick={() => step(-1)} disabled={locs.length < 2}>← Место {((current - 2 + locs.length) % locs.length) + 1}</button>
                  <button type="button" className="btn" data-testid="evidence-next" onClick={() => step(1)} disabled={locs.length < 2}>Место {(current % locs.length) + 1} →</button>
                </>
              ) : (
                <span className="muted small" data-testid="no-spans">Нет проверенных цитат для подсветки.</span>
              )}
            </div>
            <DocViewer blocks={run.document.blocks} locs={locs} current={current} />
          </div>
        </div>
      )}
    </>
  );
}

export function Evidence() {
  return (
    <RunScreen title="Доказательства" subtitle="Замечание и место в исходном документе. Подсвечены только проверенные цитаты, вырезанные из источника.">
      {(d) => <Inspector run={d.run} />}
    </RunScreen>
  );
}
