---
name: contradiction-analysis
description: Design, review or debug the cross-requirement (set-level) analysis — contradictions, inconsistencies, omissions and traceability across distant sections. Use when changing pipeline/stages.py::review_set, the set-review prompt or the relationship graph.
---

# Cross-requirement contradiction analysis

## Method the product must follow
1. Compare kinds of content pairwise, not adjacent chunks: business rules ↔ business rules; acceptance criteria ↔ rules; data definitions ↔ rules and interface fields; interface description ↔ the rest; every example ↔ the contract it illustrates; cross-references ↔ their targets.
2. Short documents go to the model whole. Long documents use bounded context per pass plus coverage tracking: every requirement must appear in at least one pass, and the report states which sections each pass saw.
3. Candidate pairs are prioritised (shared terms, shared identifiers, same data field, same status code) instead of all-pairs model calls.
4. A contradiction is published only with two verified quotations at different places (`pipeline/verify.py::_distinct_places`). An omission needs an anchor plus the inspected scope.
5. Deliberate, clearly stated design choices are not contradictions. Before reporting, the reviewer looks for text that resolves the conflict.

## Procedure for a change
1. Write or pick a synthetic document under `tests/fixtures/` with a planted conflict between distant sections and a clean control that looks similar but is consistent. Use a domain and identifiers different from the official case.
2. Change the prompt or staging. Prompts remain generic: describe the comparison method, never a specific conflict.
3. Unit-test verification behaviour with `MockProvider`: two anchors published, one anchor rejected, duplicate merged.
4. Measure with the `evaluate-reviewer` skill on documents with and without planted conflicts: recall on planted conflicts and false positives on clean controls, both reported.
5. Record the request and token cost of the new staging (`report.json → llm_calls`).

## Acceptance checks
- Planted distant conflicts are found on the development fixtures; clean controls produce no contradiction findings.
- No published contradiction has fewer than two verified spans.
- The set-review prompt contains no identifiers, values or feature names from any specific document: `grep -n "Ф-\|порог\|push" src/reqsentinel/pipeline/prompts.py` returns nothing.
