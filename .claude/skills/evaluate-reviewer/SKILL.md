---
name: evaluate-reviewer
description: Measure review quality — run the deterministic suite, then compare the full pipeline with a single-call baseline on independent synthetic documents and record reproducible results. Use for benchmark design and every scored run.
disable-model-invocation: true
---

# Benchmark design and measurement

## Layout (create on first use)
- `eval/dev/` — documents you may tune on; `eval/heldout/` — documents scored only for the final numbers.
- `eval/labels/<doc>.json` — reference defects: `{id, type, criterion, locations: [line ranges], concept}`. Read ONLY by `eval/score.py`.
- `eval/results/<date>-<run>/` — raw predictions (the `report.json` of each run and the baseline's raw answer), configuration, scores.

## Rules fixed before any scored run
1. Labels are written by someone who has not seen system output for that document, reviewed by a second reader, then frozen: commit them and record the commit hash in `eval/README.md`. Synthetic labels are not judge labels — say so wherever numbers are shown.
2. Matching is one-to-one: a prediction matches a label when the defect concept is the same and at least one cited location overlaps a labelled location. Each label is matched at most once; extra predictions for the same label count as duplicates and are reported separately, not as true positives.
3. Clean documents have no labels: precision is undefined when nothing is predicted — report "n/a (0 predictions)" and count any prediction as a false positive.
4. Baseline: one call to the same model with the whole document, the same criteria text from `rubric.py` and the same output expectations (findings with quotations). Its quotations go through the same verifier so that citation integrity is comparable. Do not cripple it.
5. Record per run: mode (LIVE/MOCK/REPLAY), model ID, date, request count, tokens, wall time.

## Procedure
1. `.venv/Scripts/python -m pytest -q` — must pass before spending quota.
2. Apply the `quota-budget` skill: count requests for the planned runs and confirm they fit today's remaining allowance.
3. Run pipeline and baseline on the same documents with `--trace-dir eval/results/<run>/traces`.
4. Score with `eval/score.py`; save per-document and aggregate TP, FP, FN, precision, recall, F1, verified-citation rate, unsupported-finding rate, completion rate, time, requests, tokens.
5. Analyse every false positive and false negative on `eval/dev/`; change prompts or code only from dev evidence.
6. Where quota allows, repeat a live run three times on two documents and report agreement of matched findings.

## Acceptance checks
- Anyone can recompute the score table from `eval/results/` with one command and no model calls.
- `grep -rn "eval/labels" src/` returns nothing.
- Reported numbers come with sample sizes; if the pipeline is worse than the baseline on a metric, the table shows it.
