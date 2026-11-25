---
name: submission-check
description: Final submission verification — inspect the local candidate package (repository, generated report, README, demo materials) against the organizers' gates and report pass, fail or unverified for each. Leaves upload and publication to the team.
disable-model-invocation: true
---

# Final submission verification

Run this on the exact commit that will be submitted. It does not upload, push or publish anything.

## Procedure
1. Clean state: `git status --short` is empty; `git log -1 --format=%h` is the commit named in the report passport.
2. Automated gate: `python tools/verify.py --release submission/report.json` — runs lint and tests and checks that the report is LIVE, COMPLETED, produced from the byte-identical organizer file by a clean checkout of the current commit, and that no private file is tracked.
3. Reproduction from a fresh copy: clone the repository into a new empty folder inside `artifacts/`, follow README.md literally (create environment, copy `.env.example` to `.env`, the user adds the key), run the documented one-line command on the organizer file, confirm a report appears at the given path. Record the commands and their output.
4. Report content (brief, section 6): Russian text; passport with document name, date, model, agent version; extraction table with report ID, document ID and wording; per-requirement review; whole-set review; summary with counts and critical defects; verdict with what to fix first. Every violation cites a place.
5. Evidence: apply the `evidence-audit` skill to `submission/report.json`.
6. Repository (brief, section 7): code and dependency file; README says how to get the key, where to put it, the run command and where the report lands; `.env.example` in the root without a key; no secrets.
7. Both input formats: one run on Markdown and one on a text PDF are recorded (live or replay, labelled).
8. Package next to the repository link: the unmodified organizer document, the generated report, optional JSON and PDF, demo materials, slides if the form asks. Student IDs are handed over by the team outside the repository.
9. Compare with the current submission form if the team saved it in `inputs/submission-instructions.md`; list every field that has no prepared material.

## Output
A table: gate, status (`pass` / `fail` / `unverified`), evidence (command, file or line). State separately whether a live generation run took place and on which commit. Do not mark anything `pass` that was not checked in this session.
