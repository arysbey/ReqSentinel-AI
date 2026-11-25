"""Structural dry run (MOCK): exercises the whole pipeline without any model.

Requirements are proposed by a transparent heuristic (blocks with an obligation verb), and every model stage after
extraction is refused, so the run is INCOMPLETE by construction. Deterministic rules, evidence verification, counts
and the report still run for real. The result is always labelled MOCK and can never be taken for an LLM analysis.
"""
from __future__ import annotations

import re

from ..errors import LLMUnavailable
from ..llm.mock import MockProvider
from ..pipeline.extract import NORMATIVE

_BLOCK = re.compile(r"^\[(B\d+)\]\s?(?!#)(.*)$")  # one rendered block per line; headings (#) are never requirements
STOP_MESSAGE = ("Структурный прогон без LLM (MOCK): проверка требований моделью не выполняется. Выделение требований "
                "сделано эвристикой по глаголам обязательства; результат не является анализом документа.")


class DryRunStop(LLMUnavailable):
    code = "MOCK_DRY_RUN"


def _blocks(prompt: str) -> list[tuple[str, str]]:
    found = []
    for line in prompt.splitlines():
        match = _BLOCK.match(line.strip())
        if match:
            found.append((match.group(1), match.group(2)))
    return found


def dry_run_handler(stage: str, system: str, prompt: str) -> dict:
    if stage != "extract":
        raise DryRunStop(STOP_MESSAGE, "Для настоящего анализа запустите живой режим (сервер с --allow-live).")
    requirements = []
    for block_id, text in _blocks(prompt):
        if NORMATIVE.search(text):
            statement = " ".join(text.split())[:180]
            if len(statement) >= 3:
                requirements.append({"block_ids": [block_id], "original_id": None, "kind": "functional",
                                     "statement": statement})
    return {"requirements": requirements, "other_blocks": []}


def dry_run_provider() -> MockProvider:
    provider = MockProvider(dry_run_handler, model="без модели (структурный прогон)")
    provider.name = "структурный прогон без LLM (MOCK, эвристика)"
    return provider
