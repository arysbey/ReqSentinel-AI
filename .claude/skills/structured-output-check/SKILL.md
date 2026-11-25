---
name: structured-output-check
description: Validate how the application requests and checks structured model output. Use when adding or changing a wire model, a prompt stage, the provider adapter or the response schema.
---

# LLM structured output validation

Path of an answer: provider (`llm/gemini.py`) → raw text → `llm/base.py::StructuredClient.call` (JSON parse, pydantic validation, one repair retry) → stage code (`pipeline/extract.py`, `pipeline/stages.py`) → evidence verification.

## Procedure
1. Wire models live in `pipeline/wire.py`. For a new field decide: enum (closed set), identifier (plain string, existence checked later in code), or free text (use the clipped aliases `Title`, `Note`, `LongText` — the API ignores `maxLength`, so over-long text is trimmed, not rejected).
2. Print the schema that is actually sent and read it: `.venv/Scripts/python -c "import json; from reqsentinel.llm.schema import response_schema; from reqsentinel.pipeline.wire import WireReview; print(json.dumps(response_schema(WireReview), indent=1))"`. It must contain no `$ref`/`$defs` and no stray `title`/`default` keys.
3. Unit-test the failure paths with `MockProvider` (no network): invalid JSON, wrong enum value, missing required field, unknown identifiers, empty lists. Expected behaviour: one repair request, then `LLMOutputError`; unknown identifiers are dropped with a note, never guessed.
4. Provider behaviour changes with model versions. Before relying on a schema feature, send ONE live request with the real schema and model (see `quota-budget`) and keep the trace under `artifacts/runs/`.
5. A truncated answer (`finishReason: MAX_TOKENS`) is an error, never a partial success.

## Acceptance checks
- `tests/test_core.py::test_invalid_output_is_repaired_once_then_fails` and `::test_schema_is_self_contained` pass.
- Every identifier coming from the model (`block_id`, `requirement_id`, criterion) is checked against the parsed document or the rubric before it reaches the report.
- No stage reads a model field that the wire model does not declare.
