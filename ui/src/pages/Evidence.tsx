import { Fragment, useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent, type PointerEvent, type ReactNode, type RefObject } from "react";
import { AssuranceTag, CategoryTag, Empty, Icon, RunScreen, SeverityTag } from "../components";
import { FINDING_TYPE_LABEL, KIND_LABEL, STATUS_SYMBOL, criterionLabel } from "../labels";
import { SPLIT_MAX, SPLIT_MIN, usePrefs } from "../prefs";
import { href, navigate, useRoute } from "../router";
import { copyText, useToast } from "../toast";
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

interface Loc { n: number; blockId: string; quote: string; location: string; start: number; end: number; counter?: boolean }

function fKey(f: Finding): string {
  return f.id || f.candidate_id;
}

function locate(evidence: Ev[], blocks: Map<string, Block>, counter = false): Loc[] {
  const out: Loc[] = [];
  for (const e of evidence) {
    if (!e.verified || !e.span) continue;
    const block = blocks.get(e.span.block_id);
    const idx = block ? block.text.indexOf(e.span.quote) : -1;
    out.push({ n: out.length + 1, blockId: e.span.block_id, quote: e.span.quote, location: e.span.location, start: idx, end: idx >= 0 ? idx + e.span.quote.length : -1, counter });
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
    parts.push(m.counter ? (
      <mark key={"c" + m.n} className="counter" data-testid="counter-mark" title="Текст, учтённый семантической проверкой">
        {block.text.slice(m.start, m.end)}
      </mark>
    ) : (
      <mark key={"m" + m.n} data-testid="evidence-mark" data-loc={m.n} className={m.n === current ? "current" : ""}>
        {block.text.slice(m.start, m.end)}
        <sup className="locno">{m.n}</sup>
      </mark>
    ));
    pos = m.end;
  }
  parts.push(<Fragment key="rest">{block.text.slice(pos)}</Fragment>);
  const unmatched = locs.filter((l) => l.start < 0 && !l.counter);
  return (
    <>
      {parts}
      {unmatched.map((l) => (
        <blockquote key={l.n} className="nomatch">Место {l.n}, цитата без подсветки (в тексте блока не найдена): «{l.quote}»</blockquote>
      ))}
    </>
  );
}

function DocViewer({ blocks, locs, extra, current, focusBlock }: { blocks: Block[]; locs: Loc[]; extra: Loc[]; current: number; focusBlock: string | null }) {
  const pane = useRef<HTMLDivElement>(null);
  const byBlock = useMemo(() => {
    const m = new Map<string, Loc[]>();
    for (const l of [...locs, ...extra]) m.set(l.blockId, [...(m.get(l.blockId) ?? []), l]);
    return m;
  }, [locs, extra]);
  const target = focusBlock ?? locs.find((l) => l.n === current)?.blockId ?? null;

  useEffect(() => {
    if (!target || !pane.current) return;
    const el = pane.current.querySelector<HTMLElement>('[data-block="' + CSS.escape(target) + '"]');
    if (el) pane.current.scrollTo({ top: Math.max(0, el.offsetTop - pane.current.clientHeight / 3) });
  }, [target]);

  return (
    <div className="doc" ref={pane} data-testid="doc-viewer" tabIndex={0} aria-label="Исходный документ" id="doc-pane">
      {blocks.map((b) => {
        const here = byBlock.get(b.id) ?? [];
        return (
          <div key={b.id} data-block={b.id} className={"blk k-" + b.kind + (here.some((l) => !l.counter) ? " hit" : "") + (b.id === target ? " cur" : "")}>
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

function Section({ title, open = true, children, icon }: { title: string; open?: boolean; children: ReactNode; icon?: string }) {
  return (
    <details className="sect" open={open}>
      <summary>{icon ? <Icon name={icon} size={14} /> : null}{title}<Icon name="down" size={15} className="chev" /></summary>
      <div className="sect-body">{children}</div>
    </details>
  );
}

function Assurance({ f, rejected }: { f: Finding; rejected: boolean }) {
  if (rejected || f.assurance === "rejected") {
    return <div className="assure crit" data-testid="assure"><Icon name="rejected" /><div><strong>Отклонённый кандидат: дефектом не считается.</strong> Его не учитывают счётчики и вердикт; он показан для прозрачности.</div></div>;
  }
  if (f.assurance === "established_by_rule") {
    return <div className="assure ok" data-testid="assure"><Icon name="confirmed" /><div><strong>Доказано программно.</strong> Утверждение проверено детерминированным правилом по тексту документа, без участия модели.</div></div>;
  }
  if (f.assurance === "critic_supported") {
    return <div className="assure ok" data-testid="assure"><Icon name="confirmed" /><div><strong>Подтверждено независимым критиком.</strong> Цитаты найдены дословно, второй проход модели проверил смысл замечания.</div></div>;
  }
  return <div className="assure warn" data-testid="assure"><Icon name="candidate" /><div><strong>Кандидат, не подтверждён.</strong> Цитаты найдены в источнике дословно, но смысловая проверка его не подтвердила и не опровергла. Решение — за человеком.</div></div>;
}

function FindingCard({ f, run, rejected, onShowBlock }: { f: Finding; run: RunData; rejected: boolean; onShowBlock: (blockId: string) => void }) {
  const reqs = new Map(run.requirements.map((r) => [r.id, r]));
  const unverifiedEv = f.evidence.filter((e) => !e.verified || !e.span);
  const counter = (f.semantic?.counter_evidence ?? []).filter((e) => e.verified && e.span);
  return (
    <article className={"card finding a-" + (rejected ? "rejected" : f.assurance)} data-testid={"finding-" + fKey(f)}>
      <div className="badges">
        <CategoryTag value={f.category} />
        <SeverityTag value={f.severity} />
        <AssuranceTag value={f.assurance} full />
        <span className="badge muted">{FINDING_TYPE_LABEL[f.type] ?? f.type}</span>
      </div>
      <h2>{f.title}</h2>
      <Assurance f={f} rejected={rejected} />
      <dl className="kv small" style={{ marginTop: 12 }}>
        <dt>Критерий</dt><dd>{criterionLabel(f.criterion)}</dd>
        <dt>Область</dt><dd>{f.scope === "set" ? "набор требований" : "одно требование"}</dd>
        {f.severity_basis ? <><dt>Основание серьёзности</dt><dd>{f.severity_basis}</dd></> : null}
        {f.found_by || f.rule_id ? <><dt>Найдено</dt><dd>{f.origin === "rule" ? "правилом " + (f.rule_id ?? "") : "моделью"}{f.found_by ? " · " + f.found_by : ""}</dd></> : null}
      </dl>
      <Section title="Пояснение" icon="info"><p>{f.explanation}</p></Section>
      {f.impact ? <Section title="Влияние" icon="risk"><p>{f.impact}</p></Section> : null}
      {f.suggestion ? <Section title="Рекомендация" icon="spark"><p>{f.suggestion}</p></Section> : null}
      <Section title="Семантическая проверка" icon="eye">
        {f.semantic ? (
          <p data-testid="semantic">
            <strong>{VERDICT_RU[f.semantic.verdict] ?? f.semantic.verdict}</strong> · метод: {METHOD_RU[f.semantic.method] ?? f.semantic.method}
            {f.semantic.reasoning ? <span className="block soft">{f.semantic.reasoning}</span> : null}
          </p>
        ) : (
          <p className="muted" data-testid="semantic">Семантическая проверка не выполнялась.</p>
        )}
        {counter.length ? (
          <div data-testid="counter-evidence">
            {counter.map((e, i) => (
              <div className="counter" key={i}>
                <div className="lbl">Учтённый текст документа · {e.span?.location}</div>
                <div className="small">«{e.span?.quote}»</div>
                <button type="button" className="btn ghost sm" onClick={() => e.span && onShowBlock(e.span.block_id)}><Icon name="eye" size={14} />Показать в документе</button>
              </div>
            ))}
          </div>
        ) : null}
      </Section>
      {f.inspected_scope ? <Section title="Где искали" open={false} icon="find"><p>{f.inspected_scope}</p></Section> : null}
      {f.verification_notes.length ? (
        <Section title={"Заметки проверки цитат · " + f.verification_notes.length} open={false} icon="check">
          <ul className="plain small">{f.verification_notes.map((n, i) => <li key={i}>{n}</li>)}</ul>
        </Section>
      ) : null}
      {unverifiedEv.length ? (
        <Section title={"Цитаты, не найденные в источнике · " + unverifiedEv.length} open={false} icon="alert">
          <ul className="plain small">
            {unverifiedEv.map((e, i) => (
              <li key={i}>
                <span className="muted">Заявлено моделью (в источнике не подтверждено, в отчёт не попадает как цитата):</span> «{e.claimed_quote}»
                {e.reason ? <div className="muted">{e.reason}</div> : null}
              </li>
            ))}
          </ul>
        </Section>
      ) : null}
      <Section title={"Связанные требования · " + f.requirement_ids.length} icon="list">
        {f.requirement_ids.length === 0 ? <p className="muted small">Не привязано к конкретному требованию.</p> : (
          <ul className="bare rel-list">
            {f.requirement_ids.map((id) => (
              <li key={id}>
                <a href={href("/evidence", { r: id })} className="strong">{id}{reqs.get(id)?.original_id ? " (" + reqs.get(id)?.original_id + ")" : ""}</a>
                <span className="muted small"> {reqs.get(id)?.statement.slice(0, 160) ?? "требование не найдено в прогоне"}</span>
                <a className="btn ghost sm" href={href("/requirements", { r: id })} aria-label={"Карточка требования " + id}><Icon name="external" size={14} />Карточка</a>
              </li>
            ))}
          </ul>
        )}
      </Section>
    </article>
  );
}

function RequirementCard({ run, id }: { run: RunData; id: string }) {
  const requirement = run.requirements.find((r) => r.id === id);
  if (!requirement) return null;
  const linked = run.findings.filter((f) => f.requirement_ids.includes(requirement.id));
  const review = run.reviews.find((r) => r.requirement_id === requirement.id);
  return (
    <article className="card" data-testid={"requirement-" + requirement.id}>
      <div className="badges"><span className="badge muted">{requirement.id}</span><span className="badge muted">{KIND_LABEL[requirement.kind] ?? requirement.kind}</span></div>
      <h2 style={{ marginTop: 10 }}>{requirement.original_id ? requirement.original_id + " · " : ""}Требование</h2>
      <p className="req-statement">{requirement.statement}</p>
      <Section title={"Замечания к требованию · " + linked.length} icon="search">
        {linked.length === 0 ? <p className="muted">Опубликованных замечаний нет.</p> : (
          <ul className="bare rel-list">
            {linked.map((f) => (
              <li key={fKey(f)}>
                <a href={href("/evidence", { f: fKey(f) })}>{fKey(f)} · {f.title}</a> <SeverityTag value={f.severity} /> <AssuranceTag value={f.assurance} />
              </li>
            ))}
          </ul>
        )}
      </Section>
      {review?.assessments.length ? (
        <Section title="Оценки по критериям" open={false} icon="check">
          <div className="crit-grid">
            {review.assessments.map((a) => (
              <div className={"crit-chip st-" + a.status} key={a.criterion} title={a.note ?? ""}>
                <span>{criterionLabel(a.criterion)}</span>
                <span className={"st " + STATUS_SYMBOL[a.status]?.tone} aria-label={STATUS_SYMBOL[a.status]?.label}>{STATUS_SYMBOL[a.status]?.sym}</span>
              </div>
            ))}
          </div>
        </Section>
      ) : null}
      <div className="actions"><a className="btn sm" href={href("/requirements", { r: requirement.id })}><Icon name="list" size={15} />Открыть в таблице требований</a></div>
    </article>
  );
}

function Resizer({ split, onChange, onCommit, box }: { split: number; onChange: (v: number) => void; onCommit: (v: number) => void; box: RefObject<HTMLDivElement | null> }) {
  const [drag, setDrag] = useState(false);
  const clamp = (v: number) => Math.round(Math.min(SPLIT_MAX, Math.max(SPLIT_MIN, v)));
  const fromPointer = (e: PointerEvent) => {
    const r = box.current?.getBoundingClientRect();
    return r && r.width ? clamp(((e.clientX - r.left) / r.width) * 100) : split;
  };
  const onKey = (e: KeyboardEvent) => {
    const step = e.shiftKey ? 8 : 2;
    let v: number | null = null;
    if (e.key === "ArrowLeft") v = split - step;
    else if (e.key === "ArrowRight") v = split + step;
    else if (e.key === "Home") v = SPLIT_MIN;
    else if (e.key === "End") v = SPLIT_MAX;
    if (v !== null) { e.preventDefault(); const c = clamp(v); onChange(c); onCommit(c); }
  };
  return (
    <div className={"resizer" + (drag ? " dragging" : "")} role="separator" aria-orientation="vertical" tabIndex={0}
      aria-label="Граница между замечанием и документом (стрелки влево и вправо)" aria-valuenow={split} aria-valuemin={SPLIT_MIN} aria-valuemax={SPLIT_MAX}
      aria-controls="doc-pane" data-testid="resizer" onKeyDown={onKey}
      onPointerDown={(e) => { e.currentTarget.setPointerCapture(e.pointerId); setDrag(true); }}
      onPointerMove={(e) => { if (drag) onChange(fromPointer(e)); }}
      onPointerUp={(e) => { if (drag) { setDrag(false); onCommit(fromPointer(e)); } }}
      onPointerCancel={() => setDrag(false)}
      onDoubleClick={() => { onChange(42); onCommit(42); }} />
  );
}

function Inspector({ run, documentName }: { run: RunData; documentName: string }) {
  const route = useRoute();
  const { prefs, set } = usePrefs();
  const { notify } = useToast();
  const fParam = route.params.get("f");
  const rParam = route.params.get("r");
  const view = route.params.get("v") === "rejected" ? "rejected" : "published";
  const blocks = useMemo(() => new Map(run.document.blocks.map((b) => [b.id, b])), [run]);
  const list = view === "rejected" ? run.rejected_findings : run.findings;

  const finding = fParam ? list.find((f) => fKey(f) === fParam) ?? run.findings.find((f) => fKey(f) === fParam) ?? run.rejected_findings.find((f) => fKey(f) === fParam) : undefined;
  const requirement = !finding && rParam ? run.requirements.find((r) => r.id === rParam) : undefined;
  const isRejected = !!finding && !run.findings.some((f) => f === finding);

  const locs = useMemo<Loc[]>(() => {
    if (finding) return locate(finding.evidence, blocks);
    if (requirement) {
      return requirement.spans.map((s, i) => {
        const b = blocks.get(s.block_id);
        const idx = b ? b.text.indexOf(s.quote) : -1;
        return { n: i + 1, blockId: s.block_id, quote: s.quote, location: s.location, start: idx, end: idx >= 0 ? idx + s.quote.length : -1 };
      });
    }
    return [];
  }, [finding, requirement, blocks]);
  const counterLocs = useMemo(() => (finding?.semantic?.counter_evidence ? locate(finding.semantic.counter_evidence, blocks, true) : []), [finding, blocks]);

  const [current, setCurrent] = useState(1);
  const [focusBlock, setFocusBlock] = useState<string | null>(null);
  const [split, setSplit] = useState(prefs.evidenceSplit);
  const [focus, setFocus] = useState(false);
  const [tab, setTab] = useState<"finding" | "source">("finding");
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => { setCurrent(1); setFocusBlock(null); }, [finding, requirement]);
  useEffect(() => setSplit(prefs.evidenceSplit), [prefs.evidenceSplit]);

  const go = useCallback((n: number) => { setFocusBlock(null); setCurrent(n); }, []);
  const step = useCallback((d: number) => { setFocusBlock(null); setCurrent((c) => ((c - 1 + d + locs.length) % locs.length) + 1); }, [locs.length]);
  const idx = finding ? list.findIndex((f) => f === finding) : -1;
  const openFinding = (f: Finding | undefined) => f && navigate("/evidence", view === "rejected" ? { v: "rejected", f: fKey(f) } : { f: fKey(f) });

  useEffect(() => {
    const onKey = (e: globalThis.KeyboardEvent) => {
      const t = e.target as HTMLElement | null;
      if (t && (t.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(t.tagName))) return;
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key === "Escape" && focus) setFocus(false);
      else if (e.key === "]" && locs.length > 1) step(1);
      else if (e.key === "[" && locs.length > 1) step(-1);
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [focus, locs.length, step]);

  const here = locs[current - 1];
  const copy = async () => {
    if (!here) return;
    const ok = await copyText(`«${here.quote}»\n— ${documentName}, ${here.location}${finding ? " (замечание " + fKey(finding) + ")" : ""}`);
    notify(ok ? "Цитата и ссылка на место скопированы" : "Не удалось скопировать: браузер не дал доступ к буферу обмена", ok ? "ok" : "warn");
  };
  const showBlock = (blockId: string) => { setFocusBlock(blockId); setTab("source"); };

  return (
    <>
      <div className="ev-toolbar">
        <div className="seg" role="tablist" aria-label="Вид списка замечаний">
          <a role="tab" aria-selected={view === "published"} className={view === "published" ? "on" : ""} href={href("/evidence")} data-testid="view-published">
            <Icon name="search" size={15} />Опубликованные ({run.findings.length})
          </a>
          <a role="tab" aria-selected={view === "rejected"} className={view === "rejected" ? "on" : ""} href={href("/evidence", { v: "rejected" })} data-testid="view-rejected">
            <Icon name="rejected" size={15} />Отклонённые ({run.rejected_findings.length})
          </a>
        </div>
        <label className="picker grow">
          <span className="sr">{view === "rejected" ? "Отклонённый кандидат" : "Замечание"}</span>
          <select data-testid="evidence-select" value={finding ? fKey(finding) : ""}
            onChange={(e) => e.target.value && navigate("/evidence", view === "rejected" ? { v: "rejected", f: e.target.value } : { f: e.target.value })}>
            <option value="">— выберите {view === "rejected" ? "отклонённого кандидата" : "замечание"} —</option>
            {list.map((f) => <option key={fKey(f)} value={fKey(f)}>{fKey(f)} · {f.title.slice(0, 90)}</option>)}
          </select>
        </label>
        <div className="row">
          <button type="button" className="btn sm" onClick={() => openFinding(list[idx - 1])} disabled={idx <= 0} data-testid="finding-prev" aria-label="Предыдущее замечание">
            <Icon name="prev" size={15} />Пред.
          </button>
          <span className="muted small num">{idx >= 0 ? `${idx + 1} / ${list.length}` : `— / ${list.length}`}</span>
          <button type="button" className="btn sm" onClick={() => openFinding(idx < 0 ? list[0] : list[idx + 1])} disabled={idx >= list.length - 1} data-testid="finding-next" aria-label="Следующее замечание">
            След.<Icon name="next" size={15} />
          </button>
          <button type="button" className={"btn sm" + (focus ? " primary" : "")} aria-pressed={focus} onClick={() => setFocus((v) => !v)} data-testid="focus-mode"
            disabled={!finding && !requirement} title="Только документ на всю ширину (Esc — выход)">
            <Icon name={focus ? "shrink" : "focus"} size={15} />{focus ? "Выйти из фокуса" : "Фокус на документе"}
          </button>
        </div>
      </div>
      {view === "rejected" ? (
        <div className="alert warn small"><Icon name="alert" /><div>Отклонённые кандидаты показаны для прозрачности. Они не являются дефектами и не входят в счётчики.</div></div>
      ) : null}
      {list.length === 0 ? <Empty title={view === "rejected" ? "Отклонённых кандидатов нет" : "Опубликованных замечаний нет"} /> : null}
      {!finding && !requirement ? (
        <Empty title="Выберите замечание или требование">Откройте замечание из списка выше, через поиск (Ctrl + K) или требование на экране «Требования».</Empty>
      ) : (
        <div className={"inspector" + (focus ? " focus-mode" : "")} ref={box} style={{ ["--split" as string]: split + "%" }} data-tab={tab} data-tour="inspector" data-testid="inspector">
          <div className="seg ev-tabs" role="tablist" aria-label="Что показать">
            <button type="button" role="tab" aria-selected={tab === "finding"} className={tab === "finding" ? "on" : ""} onClick={() => setTab("finding")} data-testid="ev-tab-finding">
              <Icon name="search" size={15} />{finding ? "Замечание" : "Требование"}
            </button>
            <button type="button" role="tab" aria-selected={tab === "source"} className={tab === "source" ? "on" : ""} onClick={() => setTab("source")} data-testid="ev-tab-source">
              <Icon name="doc" size={15} />Источник{locs.length ? " · " + locs.length : ""}
            </button>
          </div>
          <div className="left">
            {finding ? (
              <div className="ctx" data-testid="finding-context">
                <div className="row" style={{ gap: 6 }}>
                  <span className="mono muted">{fKey(finding)}</span>
                  <SeverityTag value={finding.severity} />
                  <AssuranceTag value={finding.assurance} />
                </div>
                <div className="ctx-title" title={finding.title}>{finding.title}</div>
              </div>
            ) : null}
            {finding ? <FindingCard f={finding} run={run} rejected={isRejected} onShowBlock={showBlock} /> : null}
            {requirement ? <RequirementCard run={run} id={requirement.id} /> : null}
          </div>
          <Resizer split={split} onChange={setSplit} onCommit={(v) => set("evidenceSplit", v)} box={box} />
          <div className="right">
            <div className="evnav" data-testid="evidence-nav">
              <strong className="row" style={{ gap: 6 }}><Icon name="doc" size={16} />Источник</strong>
              {locs.length > 0 ? (
                <>
                  <span className="muted small num" data-testid="evidence-pos" aria-live="polite">Место {current} из {locs.length}: {here?.location}</span>
                  <span className="grow" />
                  <button type="button" className="btn sm" data-testid="evidence-prev" onClick={() => step(-1)} disabled={locs.length < 2} aria-label="Предыдущее место ([)">
                    <Icon name="prev" size={15} />Место {((current - 2 + locs.length) % locs.length) + 1}
                  </button>
                  <button type="button" className="btn sm" data-testid="evidence-next" onClick={() => step(1)} disabled={locs.length < 2} aria-label="Следующее место (])">
                    Место {(current % locs.length) + 1}<Icon name="next" size={15} />
                  </button>
                  <button type="button" className="btn sm" onClick={copy} data-testid="copy-quote" title="Скопировать цитату со ссылкой на место">
                    <Icon name="copy" size={15} />Копировать
                  </button>
                </>
              ) : (
                <span className="muted small" data-testid="no-spans">Нет проверенных цитат для подсветки.</span>
              )}
            </div>
            {locs.length > 1 ? (
              <div className="loc-chips" role="group" aria-label="Места в документе">
                {locs.map((l) => (
                  <button key={l.n} type="button" className="loc-chip" aria-pressed={l.n === current && !focusBlock} onClick={() => go(l.n)} data-testid="loc-chip">
                    <b>{l.n}</b>{l.location}
                  </button>
                ))}
              </div>
            ) : null}
            <DocViewer blocks={run.document.blocks} locs={locs} extra={counterLocs} current={current} focusBlock={focusBlock} />
            <p className="muted xs" style={{ marginTop: 6 }}>
              Слева в поле — страница и строка. Жёлтым подсвечены цитаты замечания, зелёным — текущее место{counterLocs.length ? ", фиолетовым — текст, учтённый проверкой" : ""}. Клавиши [ и ] — переход по местам.
            </p>
          </div>
        </div>
      )}
    </>
  );
}

export function Evidence() {
  return (
    <RunScreen title="Доказательства" subtitle="Замечание рядом с исходным документом. Подсвечены только проверенные цитаты, вырезанные из источника.">
      {(d) => <Inspector run={d.run} documentName={d.run.document.name} />}
    </RunScreen>
  );
}
