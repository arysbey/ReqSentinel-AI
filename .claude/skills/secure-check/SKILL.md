---
name: secure-check
description: Project security review — secrets, untrusted document text, model output handling, file-system boundaries and the Claude harness itself. Use before every commit that touches I/O, prompts, the provider adapter, the UI or .claude/.
---

# Security review

## Procedure
1. Secrets
   - `.venv/Scripts/python -m pytest tests/test_harness.py -q -k "secrets or tracked"` — no credential-shaped strings in tracked files, `.env.example` has an empty key.
   - The key is read in `config.py`, sent only in the `x-goog-api-key` header (`llm/gemini.py`), masked in `repr`, stripped from provider error text. `grep -rn "api_key" src/` must show no logging, tracing or URL use.
   - Traces (`artifacts/runs/`) contain prompts and answers only. Open one and confirm there is no header or key field.
2. Untrusted document text
   - Document text enters prompts only through `pipeline/prompts.py::render_document`, inside `<document>`; the system prompt states the trust boundary. `tests/test_core.py::test_document_text_cannot_change_agent_behaviour` passes.
   - The runtime model has no tools, no network access and no file access; nothing in a model answer is executed, used as a path or sent anywhere.
   - Report text is Markdown generated in `report/markdown.py`; when an HTML view is added, escape every document- and model-derived string.
3. Input files
   - Size limits, extension and magic-byte checks, encrypted and image-only PDF handling: `tests/test_ingest.py` passes.
   - The output path can never equal the input path (`cli.py::check_output`).
4. Harness
   - `.venv/Scripts/python -m pytest tests/test_harness.py -q` passes (path boundaries, sibling directories, links, dummy secrets, destructive commands, commit gate, organizer hashes).
   - Re-read `docs/HARNESS.md` "Ограничения" and confirm each statement is still true; hooks are heuristics, not a sandbox.
5. Dependencies: `uv lock --check` passes; new dependencies are justified in the commit message with licence and purpose.

## Acceptance checks
- All commands above pass; nothing was skipped silently.
- A failed check is reported as failed. Assertions are never relaxed to obtain a pass.
