"""Independent evidence audit of one ReqSentinel JSON result (stage 5З). It does not import `reqsentinel`.

    python tools/evidence_audit.py <run.json> <input document> [--report <report.md>] [--json <out.json>]

Two kinds of result, never mixed:
- integrity (deterministic; any failure is an ERROR and the exit code is 1): the input file is the analysed one
  (SHA-256), every verified quotation is a block of the result and occurs in the input at its stated lines, every
  contradiction or inconsistency has verified quotations from at least two different places, every omission has an
  anchor quotation and a recorded search scope, the summary counts the quotations it reports, and every quotation the
  Markdown report shows is one of the result's quotations;
- semantic proxies (heuristics; WARNINGs, never a proof either way): a quotation that shares no word or number with
  the claim it is cited for, or the two places of a contradiction quoting the same text. Whether a quotation really
  establishes the claim is a reading task for a person (the evidence-audit skill, step 5).

Every check counts the items of its class it examined; a class with items that a check did not examine is an ERROR
("checked silently less than it claims"), and a class without items is reported as "нет таких", not as passed. A PDF
input is not re-read here: its line check is reported as skipped (with the count), and only the internal consistency
of the result is checked for it.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

TWO_PLACES = ("contradiction", "inconsistency")
_MARKUP = re.compile(r"[*_`#|>]")
_BULLET = re.compile(r"^\s*(?:[-+]|\d+[.)])\s+")
_WORD = re.compile(r"[A-Za-zА-Яа-яЁё]{4,}|\d+(?:[.,]\d+)*")
_REPORT_QUOTE = re.compile(r"«([^»\n]{4,})»\s+—\s+(?:строк|стр\.)")
# report/markdown.py::_text writes «<» as «&lt;» and escapes link syntax; a shown quotation is compared after undoing
# exactly these replacements (stage 5З: found by the live dev run, where a quoted «<token>» was reported as missing)
_RENDERED = (("&lt;", "<"), ("!\\[", "!["), ("]\\(", "]("))


def unrender(text: str) -> str:
    """A quotation as the Markdown report shows it, back in the source characters (only the renderer's own escapes)."""
    for shown, source in _RENDERED:
        text = text.replace(shown, source)
    return text


def norm(text: str) -> str:
    """The input text as the parser sees it: no list bullets, table pipes, heading or emphasis marks, single spaces."""
    lines = [_BULLET.sub(" ", line) for line in text.splitlines()]
    return re.sub(r"\s+", " ", _MARKUP.sub(" ", " ".join(lines))).strip()


def _stems(text: str) -> set[str]:
    return {word.lower().replace("ё", "е")[:5] for word in _WORD.findall(text or "")}


@dataclass
class Audit:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    classes: dict[str, list[int]] = field(default_factory=dict)  # class -> [items, examined]
    skipped: dict[str, int] = field(default_factory=dict)

    def count(self, name: str, items: int = 0, examined: int = 0) -> None:
        entry = self.classes.setdefault(name, [0, 0])
        entry[0] += items
        entry[1] += examined

    def close(self) -> None:
        for name, (items, examined) in self.classes.items():
            if examined < items:
                self.errors.append(f"класс «{name}»: проверено {examined} из {items} — проверка пропустила элементы")


def _distinct_places(spans: list[dict]) -> int:
    """Places that do not overlap: different blocks, or line ranges that do not intersect."""
    kept: list[dict] = []
    for span in spans:
        if not any(_same_place(span, other) for other in kept):
            kept.append(span)
    return len(kept)


def _same_place(first: dict, second: dict) -> bool:
    if first.get("block_id") != second.get("block_id"):
        return False
    a, b = (first.get("line_start"), first.get("line_end")), (second.get("line_start"), second.get("line_end"))
    if None in a or None in b:
        return True
    return not (a[1] < b[0] or b[1] < a[0])


def audit(run: dict, source: Path, report: str | None = None) -> Audit:
    result = Audit()
    for name in ("исходный файл", "проверенные цитаты", "противоречия и несогласованности", "пропуски"):
        result.count(name)  # listed even when empty: «нет таких», never «passed»
    raw = source.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    result.count("исходный файл", 1, 1)
    expected = (run.get("passport") or {}).get("document_sha256")
    if expected != digest:
        result.errors.append(f"SHA-256 входного файла {digest[:12]}… не совпадает с паспортом ({str(expected)[:12]}…)")
    document = run.get("document") or {}
    blocks = {block["id"]: block for block in document.get("blocks", [])}
    pdf = (document.get("format") or "").lower() == "pdf" or source.suffix.lower() == ".pdf"
    lines = [] if pdf else raw.decode("utf-8").splitlines()
    candidates = [finding for finding in [*run.get("findings", []), *run.get("rejected_findings", [])]
                  if not finding.get("hypothesis_of")]
    published = run.get("findings", [])
    spans_total = 0
    for finding in candidates:
        for index, evidence in enumerate(finding.get("evidence", [])):
            if not evidence.get("verified"):
                continue
            spans_total += 1
            result.count("проверенные цитаты", 1)
            name = f"{finding.get('id') or finding.get('candidate_id')}#{index + 1}"
            span = evidence.get("span")
            if not span:
                result.errors.append(f"{name}: цитата помечена проверенной, но места нет")
                result.count("проверенные цитаты", 0, 1)
                continue
            block = blocks.get(span.get("block_id"))
            if block is None:
                result.errors.append(f"{name}: ссылка на несуществующий блок {span.get('block_id')}")
            elif span.get("quote", "") not in block.get("text", ""):
                result.errors.append(f"{name}: цитата не входит в текст своего блока {span.get('block_id')}")
            if pdf:
                result.skipped["сверка цитат с PDF по строкам"] = result.skipped.get("сверка цитат с PDF по строкам", 0) + 1
            else:
                start, end = span.get("line_start"), span.get("line_end")
                if not isinstance(start, int) or not isinstance(end, int) or not 1 <= start <= end <= len(lines):
                    result.errors.append(f"{name}: строки {start}–{end} вне документа")
                elif norm(span.get("quote", "")) not in norm("\n".join(lines[start - 1:end])):
                    result.errors.append(f"{name}: цитата не найдена в строках {start}–{end} входного файла")
            result.count("проверенные цитаты", 0, 1)
    for finding in published:
        spans = [item["span"] for item in finding.get("evidence", []) if item.get("verified") and item.get("span")]
        kind = finding.get("type")
        claim = f"{finding.get('title', '')} {finding.get('explanation', '')}"
        if kind in TWO_PLACES:
            result.count("противоречия и несогласованности", 1)
            if _distinct_places(spans) < 2:
                result.errors.append(f"{finding.get('id')}: {kind} опирается меньше чем на два разных места")
            texts = {norm(span.get("quote", "")) for span in spans}
            if len(spans) >= 2 and len(texts) == 1:
                result.warnings.append(f"{finding.get('id')}: оба места противоречия цитируют один и тот же текст")
            result.count("противоречия и несогласованности", 0, 1)
        if kind == "omission":
            result.count("пропуски", 1)
            if not spans:
                result.errors.append(f"{finding.get('id')}: пропуск без опорной цитаты")
            if not (finding.get("inspected_scope") or "").strip():
                result.errors.append(f"{finding.get('id')}: пропуск без указания, где искали недостающее")
            result.count("пропуски", 0, 1)
        result.count("смысловая связь цитат (эвристика)", len(spans))
        claim_words = _stems(claim)
        for span in spans:
            if not _stems(span.get("quote", "")) & claim_words:
                result.warnings.append(f"{finding.get('id')}: цитата «{span.get('quote', '')[:60]}» не имеет общих слов или "
                                       "чисел с утверждением — проверить вручную, подтверждает ли она его")
            result.count("смысловая связь цитат (эвристика)", 0, 1)
    summary = run.get("summary") or {}
    result.count("итоговые счётчики", 1, 1)
    if summary.get("evidence_verified") is not None and summary["evidence_verified"] != spans_total:
        result.errors.append(f"summary.evidence_verified = {summary['evidence_verified']}, а проверенных цитат у "
                             f"кандидатов {spans_total}")
    if report is None:
        result.skipped["сверка цитат Markdown-отчёта с результатом (отчёт не передан)"] = 0
    else:
        quotes = [span["span"]["quote"] for finding in [*run.get("findings", []), *run.get("rejected_findings", [])]
                  for span in finding.get("evidence", []) if span.get("verified") and span.get("span")]
        quotes += [item["span"]["quote"] for finding in run.get("findings", [])
                   for item in ((finding.get("semantic") or {}).get("counter_evidence") or []) if item.get("span")]
        quotes += [span["quote"] for requirement in run.get("requirements", []) for span in requirement.get("spans", [])]
        shown = _REPORT_QUOTE.findall(report)
        result.count("цитаты в Markdown-отчёте", len(shown))
        known = [norm(quote) for quote in quotes]
        for text in shown:
            head = norm(unrender(text.rstrip("…").rstrip()))
            if not any(head in quote for quote in known):
                result.errors.append(f"в отчёте цитата «{text[:60]}», которой нет среди цитат результата")
            result.count("цитаты в Markdown-отчёте", 0, 1)
    result.close()
    return result


def render(result: Audit) -> str:
    lines = ["Целостность (детерминированные проверки):"]
    for name, (items, examined) in result.classes.items():
        if name.endswith("(эвристика)"):
            continue
        lines.append(f"- {name}: {examined} из {items}" if items else f"- {name}: нет таких")
    for name, count in result.skipped.items():
        lines.append(f"- ПРОПУЩЕНО: {name}{f' — {count}' if count else ''} (не проверялось, проверенным не считается)")
    lines.append(f"Ошибок целостности: {len(result.errors)}")
    lines += [f"  ERROR {item}" for item in result.errors]
    heuristic = result.classes.get("смысловая связь цитат (эвристика)", [0, 0])
    lines.append(f"Смысловые эвристики (не доказательство): проверено цитат {heuristic[1]} из {heuristic[0]}, "
                 f"предупреждений {len(result.warnings)}")
    lines += [f"  WARN {item}" for item in result.warnings]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run")
    parser.add_argument("source")
    parser.add_argument("--report")
    parser.add_argument("--json", dest="json_out")
    args = parser.parse_args(argv)
    run = json.loads(Path(args.run).read_text(encoding="utf-8"))
    report = Path(args.report).read_text(encoding="utf-8") if args.report else None
    result = audit(run, Path(args.source), report)
    print(render(result))
    if args.json_out:
        Path(args.json_out).write_text(json.dumps({"errors": result.errors, "warnings": result.warnings,
                                                   "classes": result.classes, "skipped": result.skipped},
                                                  ensure_ascii=False, indent=2), encoding="utf-8")
    return 1 if result.errors else 0


if __name__ == "__main__":
    sys.exit(main())
