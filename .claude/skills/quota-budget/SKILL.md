---
name: quota-budget
description: Plan and account for free-tier Gemini API usage before any live model call — runs, benchmarks, smoke tests. Use before every action that spends model requests.
---

# API quota management (free tier only)

Facts verified on 2026-11-25 (re-check when they matter): free-tier limits are per Google Cloud project, not per key; the numbers are shown only in Google AI Studio for the signed-in owner; daily quotas reset at midnight Pacific time; free-tier content may be used by Google to improve products, so never send confidential documents. Never enable billing or switch to a paid model.

## Procedure
1. Estimate before running. One review costs `1 (extraction) + ceil(requirements / REQSENTINEL_REVIEW_BATCH) + set-review passes` requests; the official document took 6 requests and about 75 thousand tokens on `gemini-3.6-flash`. Retries after HTTP 429/503 add to the count.
2. Read what was already spent today: `ls artifacts/runs/` and count trace files for today's date (each file is one answered request; failed attempts are in `llm_calls[].attempts` of the JSON result).
3. If the plan would exceed roughly half of the remaining daily allowance, cut scope: fewer documents, `--replay` for wiring checks, `--resume` to reuse answers of an interrupted run.
4. Run with `--trace-dir artifacts/runs` so every answer is kept and never has to be paid for twice.
5. On `LLM_QUOTA` with a daily quota id: stop. Do not loop. Switch the model only through `GEMINI_MODEL` / `GEMINI_FALLBACK_MODELS` and record the change.
6. After the run, add a line to `docs/STATUS.md`: date, purpose, model, requests, tokens.

## Hard rules
- Unit tests never call the provider (`MockProvider` only). Live tests are marked `live` and run only with `--run-live`.
- Budgets are enforced in code (`REQSENTINEL_MAX_REQUESTS`, `REQSENTINEL_MAX_TOTAL_TOKENS`); do not raise them to get a run through without recording why.
- The fallback chain is explicit and visible in the report passport; a mock or replay answer is never presented as live inference.

## Acceptance checks
- Every live run has a trace directory and a line in `docs/STATUS.md`.
- No request was repeated that `--resume` or `--replay` could have served.
