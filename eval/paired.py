"""Paired-comparison precondition for an evaluation run (stage 5Ж). Usage:

    .venv/Scripts/python -I eval/paired.py artifacts/eval/<run folder>

`eval/score.py` (frozen with the held-out set) takes the list of systems from the predictions it finds. When a requested
system left no prediction at all, its "paired set" is then computed over the remaining system alone and reads like a
comparison. This module adds the missing precondition without changing the frozen matching rules: the systems the run
was asked to evaluate (`systems` in manifest.json, written by `eval/run_eval.py` since stage 5Ж) must all have
predictions, otherwise no score is written. A run whose manifest does not record its systems (written before stage 5Ж)
cannot establish a paired comparison and is refused too.

Scoring itself is `score.score_run` unchanged: this entry point only refuses or delegates.

Superseded by protocol v2 (`eval/protocol_v2.py`, stage 5З), which also requires the declared document set and
reports every (system, document) cell with explicit denominators. Kept unchanged so that 5Ж results can be
reproduced; its `score.json` carries no protocol stamp, and `eval/export_summary.py` does not accept it for a new
comparative claim.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import score  # noqa: E402  (frozen protocol code, imported unchanged)


def requested_problems(folder: Path) -> list[str]:
    """Why the run cannot give a paired comparison of the systems it was asked to evaluate; empty when it can."""
    manifest_path = folder / "manifest.json"
    if not manifest_path.is_file():
        return ["нет manifest.json: заявленные системы прогона неизвестны"]
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    requested = manifest.get("systems")
    if not isinstance(requested, list) or not requested or not all(isinstance(name, str) for name in requested):
        return ["manifest.json не записывает заявленные системы (прогон сделан до этапа 5Ж): парное сравнение не установлено"]
    present = {json.loads(path.read_text(encoding="utf-8")).get("system") for path in folder.glob("*/*.prediction.json")}
    problems = [f"заявленная система {name} не оставила ни одного предсказания" for name in requested if name not in present]
    extra = sorted(name for name in present if name not in requested)
    if extra:
        problems.append(f"предсказания систем, которые прогон не заявлял: {', '.join(map(str, extra))}")
    return problems


def score_paired(folder: Path) -> dict:
    problems = requested_problems(folder)
    if problems:
        raise SystemExit("парная оценка невозможна: " + "; ".join(problems))
    return score.score_run(folder)


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    folder = Path(sys.argv[1])
    print("ВНИМАНИЕ: eval/paired.py — исторический вход этапа 5Ж; для новых оценок — eval/protocol_v2.py.", file=sys.stderr)
    result = score_paired(folder)
    (folder / "score.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    (folder / "score.md").write_text(score.render(result, folder), encoding="utf-8")
    print((folder / "score.md").read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
