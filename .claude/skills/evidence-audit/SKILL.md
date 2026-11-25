---
name: evidence-audit
description: Audit that every quotation and location in a generated report really exists in the input document, and review changes to the evidence verification code. Use on every candidate report before it is shown to anyone and after editing pipeline/verify.py or textnorm.py.
---

# Evidence and source-anchor verification

Rule of the product: a finding is published only with quotations cut from the source text (`pipeline/verify.py`). This skill checks that the rule held for a concrete report.

## Procedure
1. Take the JSON result next to the report (`report.json`) and the input file it names. Confirm `passport.document_sha256` equals `sha256sum <input>`.
2. Independent re-check, not using the application's matcher — for every evidence item with `verified: true`:
   - open the input at `span.line_start..span.line_end` (Markdown) or the stated page (PDF);
   - confirm `span.quote` occurs there verbatim apart from the structural markers the parser removes (list bullets, table pipes, heading marks).
   A ten-line Python loop over `findings[*].evidence[*].span` comparing against `Path(input).read_text().splitlines()` is enough; do not import `reqsentinel` for this check.
3. For each contradiction or inconsistency finding confirm two verified spans at different places.
4. For each omission confirm an anchor span plus a non-empty `inspected_scope`.
5. Read ten findings (all of them if fewer) and judge the semantic link: does the quotation actually support the claim? A real quotation under a wrong interpretation is still a defect of the report — list such findings for the lead; do not edit the report by hand.
6. Check `rejected_findings`: the reason must be specific (block missing, fragment not found, single anchor for a contradiction, duplicate). A large share of "fragment not found" means the rendering shown to the model and the matcher disagree — fix the code, not the data.

## Acceptance checks
- Step 2 mismatches: 0.
- `summary.evidence_verified` equals the number of spans you re-checked plus those of rejected candidates.
- Nothing in the Markdown report that looks like a quotation («…» — строка N) is absent from the JSON spans.

## When changing the matcher
Add a test in `tests/test_core.py` for the new tolerance and a counter-test proving a fabricated fragment is still rejected. Tolerances may cover markup, whitespace and typography only — never wording.
