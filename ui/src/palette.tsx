import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { Modal } from "./components";
import { Icon } from "./icons";
import { FINDING_TYPE_LABEL } from "./labels";
import { NAV } from "./nav";
import { navigate } from "./router";
import { useWorkspace } from "./store";

interface Item { id: string; group: string; icon: string; title: string; detail: string; keys: string; run: () => void }

const GROUP_ORDER = ["Экраны", "Требования", "Замечания", "Прогоны"];
const LIMIT = 8;

function norm(s: string): string {
  return s.toLowerCase().replace(/ё/g, "е");
}

/** Global search over screens, runs and the requirements and findings of the current run (all real loaded data). */
export function CommandPalette({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { runs, detail, setCurrentId } = useWorkspace();
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const input = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLUListElement>(null);

  useEffect(() => {
    if (open) {
      setQuery("");
      setActive(0);
      window.setTimeout(() => input.current?.focus(), 0);
    }
  }, [open]);

  const all = useMemo<Item[]>(() => {
    const out: Item[] = NAV.map((n) => ({
      id: "nav:" + n.key, group: "Экраны", icon: n.icon, title: n.label, detail: n.hint, keys: norm(n.label + " " + n.hint),
      run: () => navigate(n.path),
    }));
    if (detail) {
      for (const r of detail.run.requirements) {
        out.push({
          id: "req:" + r.id, group: "Требования", icon: "list", title: r.id + (r.original_id ? " · " + r.original_id : ""), detail: r.statement,
          keys: norm(r.id + " " + (r.original_id ?? "") + " " + r.statement), run: () => navigate("/requirements", { r: r.id }),
        });
      }
      for (const f of detail.run.findings) {
        out.push({
          id: "f:" + f.id, group: "Замечания", icon: f.category === "question" ? "question" : "search", title: f.id + " · " + f.title,
          detail: (FINDING_TYPE_LABEL[f.type] ?? f.type) + " · " + f.requirement_ids.join(", "),
          keys: norm(f.id + " " + f.title + " " + f.type + " " + f.requirement_ids.join(" ")), run: () => navigate("/evidence", { f: f.id }),
        });
      }
    }
    for (const r of runs.filter((x) => !x.error)) {
      out.push({
        id: "run:" + r.id, group: "Прогоны", icon: "layers", title: r.title ?? r.id, detail: r.id + " · " + (r.mode ?? "") + " · " + (r.model ?? ""),
        keys: norm(r.id + " " + (r.title ?? "") + " " + (r.document_name ?? "") + " " + (r.mode ?? "")),
        run: () => { setCurrentId(r.id); navigate("/"); },
      });
    }
    return out;
  }, [detail, runs, setCurrentId]);

  const results = useMemo(() => {
    const q = norm(query.trim());
    const groups = new Map<string, Item[]>();
    for (const item of all) {
      if (q) {
        const at = item.keys.indexOf(q);
        if (at < 0) continue;
      } else if (item.group !== "Экраны" && item.group !== "Прогоны") continue;
      const bucket = groups.get(item.group) ?? [];
      if (bucket.length < LIMIT) bucket.push(item);
      groups.set(item.group, bucket);
    }
    const ranked = (items: Item[]) => q ? [...items].sort((a, b) => Number(!a.keys.startsWith(q)) - Number(!b.keys.startsWith(q))) : items;
    return GROUP_ORDER.filter((g) => groups.has(g)).flatMap((g) => ranked(groups.get(g) ?? []));
  }, [all, query]);

  useEffect(() => setActive(0), [query]);
  useEffect(() => {
    list.current?.querySelector<HTMLElement>('[aria-selected="true"]')?.scrollIntoView({ block: "nearest" });
  }, [active]);

  const choose = (item: Item | undefined) => {
    if (!item) return;
    onClose();
    item.run();
  };
  const onKey = (e: KeyboardEvent) => {
    if (e.key === "ArrowDown") { e.preventDefault(); setActive((i) => Math.min(results.length - 1, i + 1)); }
    else if (e.key === "ArrowUp") { e.preventDefault(); setActive((i) => Math.max(0, i - 1)); }
    else if (e.key === "Home") { e.preventDefault(); setActive(0); }
    else if (e.key === "End") { e.preventDefault(); setActive(results.length - 1); }
    else if (e.key === "Enter") { e.preventDefault(); choose(results[active]); }
  };

  let lastGroup = "";
  return (
    <Modal open={open} onClose={onClose} label="Поиск и команды" className="palette" testId="palette">
      <div className="palette-input">
        <Icon name="find" />
        <input
          ref={input} type="text" role="combobox" aria-expanded="true" aria-controls="palette-list" aria-autocomplete="list"
          aria-activedescendant={results[active] ? "pi-" + results[active].id : undefined} placeholder="Экран, требование (REQ-012), замечание, прогон…"
          value={query} onChange={(e) => setQuery(e.target.value)} onKeyDown={onKey} data-testid="palette-input" aria-label="Что найти"
        />
        <span className="kbd">Esc</span>
      </div>
      <ul className="palette-list" role="listbox" id="palette-list" ref={list} aria-label="Результаты поиска">
        {results.length === 0 ? <li className="palette-group" role="presentation">Ничего не найдено{detail ? "" : " (прогон не загружен)"}</li> : null}
        {results.map((item, i) => {
          const head = item.group !== lastGroup ? <li className="palette-group" role="presentation" key={"g" + item.group}>{item.group}</li> : null;
          lastGroup = item.group;
          return [
            head,
            <li key={item.id} id={"pi-" + item.id} role="option" aria-selected={i === active} className="palette-item" data-testid="palette-item"
              onMouseMove={() => setActive(i)} onClick={() => choose(item)}>
              <Icon name={item.icon} size={17} />
              <span style={{ minWidth: 0 }}>
                <span className="t block">{item.title}</span>
                <span className="d block">{item.detail}</span>
              </span>
              {i === active ? <Icon name="forward" size={15} /> : <span />}
            </li>,
          ];
        })}
      </ul>
      <div className="palette-foot">
        <span><span className="kbd">↑</span> <span className="kbd">↓</span> выбор</span>
        <span><span className="kbd">Enter</span> открыть</span>
        <span><span className="kbd">Ctrl</span> + <span className="kbd">K</span> поиск с любого экрана</span>
      </div>
    </Modal>
  );
}
