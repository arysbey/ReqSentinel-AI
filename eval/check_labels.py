"""Validate evaluation labels against their documents (stdlib only).

Usage (from the project root):
    .venv/Scripts/python -I eval/check_labels.py [--freeze]

Checks, for every eval/labels/<split>/<name>.json:
  * required fields and allowed values;
  * every quote occurs EXACTLY ONCE in eval/<split>/<name>.md (whitespace collapsed);
  * every document has a label file and vice versa;
  * documents have 35-90 lines.
Prints the 1-based line range of each quote. Exit code 1 on any problem.
--freeze writes eval/labels/heldout.sha256 (SHA-256 of held-out documents and labels, and of score.py and
check_labels.py, so the matching protocol cannot change after the freeze without a logged re-freeze). Line endings
are normalised (CRLF -> LF) before hashing, so the check does not depend on Git's line-ending conversion.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

EVAL = Path(__file__).resolve().parent
SPLITS = ("dev", "heldout")
FAMILIES = {
    "conflict": {"contradiction", "inconsistency"},
    "missing": {"omission", "incomplete", "traceability_gap"},
    "vague": {"ambiguity", "unverifiable"},
    "structure": {"not_singular", "nonconforming", "redundancy", "terminology"},
    "design": {"design_constraint", "infeasible", "incorrect", "unnecessary"},
}
EXTRA_TYPES = {"other"}
CATEGORIES = {"defect", "question"}
SEVERITIES = {"critical", "major", "minor", "info"}

problems: list[str] = []


def err(msg: str) -> None:
    problems.append(msg)
    print("ERROR:", msg)


def collapse(text: str) -> tuple[str, list[int]]:
    """Collapse whitespace runs to one space; return text and index -> 1-based line map."""
    out: list[str] = []
    lines: list[int] = []
    line = 1
    prev_space = True  # strips leading whitespace
    for ch in text:
        if ch.isspace():
            if not prev_space:
                out.append(" ")
                lines.append(line)
                prev_space = True
            if ch == "\n":
                line += 1
        else:
            out.append(ch)
            lines.append(line)
            prev_space = False
    return "".join(out), lines


def norm(quote: str) -> str:
    return " ".join(quote.split())


def check_quote(doc_text: str, line_map: list[int], quote, where: str) -> str:
    if not isinstance(quote, str) or not quote.strip():
        err(f"{where}: empty or non-string quote")
        return "?"
    q = norm(quote)
    count = doc_text.count(q)
    if count != 1:
        err(f"{where}: quote occurs {count} times (need exactly 1): {q[:70]!r}")
        return "?"
    start = doc_text.index(q)
    first, last = line_map[start], line_map[start + len(q) - 1]
    return f"{first}" if first == last else f"{first}-{last}"


def check_label(split: str, label_path: Path) -> dict:
    stats = {"defects": 0, "optional": 0, "traps": 0, "reqs": 0}
    name = label_path.stem
    where0 = f"{split}/{name}"
    doc_path = EVAL / split / f"{name}.md"
    if not doc_path.exists():
        err(f"{where0}: document {doc_path} missing")
        return stats
    try:
        label = json.loads(label_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        err(f"{where0}: invalid JSON: {exc}")
        return stats
    raw = doc_path.read_text(encoding="utf-8")
    n_lines = len(raw.splitlines())
    if not 35 <= n_lines <= 90:
        err(f"{where0}: document has {n_lines} lines (need 35-90)")
    text, line_map = collapse(raw)

    if label.get("document") != f"{split}/{name}.md":
        err(f"{where0}: field 'document' must be {split}/{name}.md")
    if not isinstance(label.get("clean"), bool):
        err(f"{where0}: 'clean' must be boolean")
    for key in ("defects", "traps", "requirements"):
        if not isinstance(label.get(key), list):
            err(f"{where0}: '{key}' must be a list")
            return stats
    if label["clean"] and any(not d.get("optional") for d in label["defects"]):
        err(f"{where0}: clean document must not have non-optional defects")
    if not label["clean"] and not any(not d.get("optional") for d in label["defects"]):
        err(f"{where0}: non-clean document has no non-optional defects")

    ids: set[str] = set()
    for d in label["defects"]:
        did = d.get("id", "?")
        w = f"{where0}:{did}"
        if did in ids:
            err(f"{w}: duplicate id")
        ids.add(did)
        fam = d.get("family")
        if fam not in FAMILIES:
            err(f"{w}: family {fam!r} not allowed")
        types = d.get("types")
        if not isinstance(types, list) or not types:
            err(f"{w}: 'types' must be a non-empty list")
        else:
            allowed = set().union(*FAMILIES.values()) | EXTRA_TYPES
            for t in types:
                if t not in allowed:
                    err(f"{w}: type {t!r} not allowed")
            if fam in FAMILIES and not (set(types) & FAMILIES[fam]):
                err(f"{w}: no type of 'types' belongs to family {fam!r}")
        if d.get("category") not in CATEGORIES:
            err(f"{w}: category must be one of {sorted(CATEGORIES)}")
        if d.get("severity_at_least") not in SEVERITIES:
            err(f"{w}: severity_at_least must be one of {sorted(SEVERITIES)}")
        if not isinstance(d.get("optional"), bool):
            err(f"{w}: 'optional' must be boolean")
        locs = d.get("locations")
        ml = d.get("min_locations")
        if not isinstance(ml, int) or ml < 1:
            err(f"{w}: min_locations must be an integer >= 1")
        if not isinstance(locs, list) or not locs:
            err(f"{w}: 'locations' must be a non-empty list")
            continue
        if isinstance(ml, int) and ml > len(locs):
            err(f"{w}: min_locations {ml} > number of locations {len(locs)}")
        if not str(d.get("summary", "")).strip():
            err(f"{w}: empty summary")
        ranges = [check_quote(text, line_map, loc.get("quote"), f"{w} loc") for loc in locs]
        print(f"  {where0} {did} [{fam}/{d.get('category')}{'/optional' if d.get('optional') else ''}] lines: {', '.join(ranges)}")
        stats["defects"] += 1
        stats["optional"] += 1 if d.get("optional") else 0

    for t in label["traps"]:
        tid = t.get("id", "?")
        w = f"{where0}:{tid}"
        if tid in ids:
            err(f"{w}: duplicate id")
        ids.add(tid)
        if not str(t.get("summary", "")).strip() or not str(t.get("why_not_a_defect", "")).strip():
            err(f"{w}: summary and why_not_a_defect are required")
        locs = t.get("locations")
        if not isinstance(locs, list) or not locs:
            err(f"{w}: 'locations' must be a non-empty list")
            continue
        ranges = [check_quote(text, line_map, loc.get("quote"), f"{w} loc") for loc in locs]
        print(f"  {where0} {tid} [trap] lines: {', '.join(ranges)}")
        stats["traps"] += 1

    seen_ids: set[str] = set()
    for r in label["requirements"]:
        oid = r.get("original_id")
        if not oid or oid in seen_ids:
            err(f"{where0}: requirement original_id missing or duplicated: {oid!r}")
        seen_ids.add(str(oid))
        check_quote(text, line_map, r.get("quote"), f"{where0} requirement {oid}")
        stats["reqs"] += 1
    if not label["requirements"] or not 6 <= len(label["requirements"]) <= 15:
        err(f"{where0}: {len(label['requirements'])} requirements (need 6-15)")
    return stats


def content_digest(path: Path) -> str:
    """SHA-256 of the file with CRLF normalised to LF, so a Git checkout with any line-ending setting verifies."""
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def freeze() -> None:
    # The held-out documents, their labels and the code that defines the matching protocol are frozen together.
    files: list[Path] = (sorted((EVAL / "heldout").glob("*.md")) + sorted((EVAL / "labels" / "heldout").glob("*.json"))
                         + [EVAL / "score.py", EVAL / "check_labels.py"])
    lines = []
    for f in files:
        digest = content_digest(f)
        lines.append(f"{digest}  {f.relative_to(EVAL).as_posix()}")
    lines.sort(key=lambda s: s.split("  ", 1)[1])
    (EVAL / "labels" / "heldout.sha256").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"Frozen {len(lines)} files -> eval/labels/heldout.sha256")


def main() -> int:
    totals: dict[str, dict[str, int]] = {}
    for split in SPLITS:
        docs = {p.stem for p in (EVAL / split).glob("*.md")}
        labels = {p.stem for p in (EVAL / "labels" / split).glob("*.json")}
        for missing in sorted(docs - labels):
            err(f"{split}/{missing}.md has no label file")
        for extra in sorted(labels - docs):
            err(f"labels/{split}/{extra}.json has no document")
        agg = {"docs": 0, "defects": 0, "optional": 0, "traps": 0, "reqs": 0}
        for lp in sorted((EVAL / "labels" / split).glob("*.json")):
            s = check_label(split, lp)
            agg["docs"] += 1
            for k in ("defects", "optional", "traps", "reqs"):
                agg[k] += s[k]
        totals[split] = agg
    print()
    for split, agg in totals.items():
        print(f"{split}: documents={agg['docs']} defects={agg['defects']} (optional={agg['optional']}) "
              f"traps={agg['traps']} requirements={agg['reqs']}")
    if problems:
        print(f"\nFAILED: {len(problems)} problem(s)")
        return 1
    print("\nOK: all labels valid")
    if "--freeze" in sys.argv:
        freeze()
    return 0


if __name__ == "__main__":
    sys.exit(main())
