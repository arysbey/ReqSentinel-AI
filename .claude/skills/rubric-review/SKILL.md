---
name: rubric-review
description: Review or change the requirements-quality rubric (criteria, statuses, severity, readiness rule) in src/reqsentinel/rubric.py and its use in prompts and the report. Use before editing criteria or severity rules.
---

# Requirements-engineering quality criteria

The rubric lives in one place: `src/reqsentinel/rubric.py`. Prompts, wire models and the report are generated from it — do not restate criteria anywhere else.

## Facts that must stay true
- Criterion names follow ISO/IEC/IEEE 29148:2018 clause 5.2.5 (individual: necessary, appropriate, unambiguous, complete, singular, feasible, verifiable, correct, conforming) and 5.2.6 (set: complete, consistent, feasible, comprehensible, able to be validated), plus IEEE Std 830-1998 clause 4.3 (correct, unambiguous, complete, consistent, ranked for importance and/or stability, verifiable, modifiable, traceable). These lists were cross-checked against public secondary sources on 2026-11-25; the normative text was not read.
- Definitions are our operational wording. Never present them as quotations and never claim certification.
- Statuses: PASS, FAIL, NOT_APPLICABLE, UNCERTAIN. A final FAIL exists only when a verified finding supports it (`pipeline/stages.py::settle_statuses`).

## Procedure for a change
1. State which review failure the change fixes (a missed defect class or a false-positive class) and show the synthetic document that demonstrates it.
2. Edit `rubric.py`: `guide` (English instruction to the model) and `meaning` (Russian text for the report). Keep each guide to one sentence that a tester could apply.
3. If a criterion is added or removed: `pipeline/wire.py::WireStatuses` must mirror `INDIVIDUAL_IDS` (an assertion at import time enforces it); bump `RUBRIC_VERSION`.
4. Guides must be document-independent. Reject any wording that names features, identifiers or values of a specific document.
5. Run `.venv/Scripts/python -m pytest -q`, then re-score the development fixtures with the `evaluate-reviewer` skill and compare precision and recall before and after.

## Acceptance checks
- `RUBRIC_VERSION` changed whenever a guide, criterion or severity rule changed.
- The report's methodology appendix shows the new wording (it is rendered from `rubric.py`).
- No criterion text appears outside `rubric.py`: `grep -rn "character-for-character" src/` shows prompts only, and `grep -rn "Необходимость" src/` shows `rubric.py` only.
