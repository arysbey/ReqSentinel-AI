"""Pipeline orchestration. The CLI and any UI call `analyse()`; there is one analysis engine."""
from __future__ import annotations

import subprocess
import time
import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from .. import __version__
from ..config import Settings
from ..ingest import load_document
from ..llm.base import Budget, Provider, StructuredClient, load_resume
from ..models import AnalysisRun, BlockKind, BlockRole, Document, RunPassport
from ..rubric import RUBRIC_VERSION
from .decide import decide, order_and_number, summarise
from .extract import extract_requirements
from .stages import review_requirements, review_set, settle_statuses
from .verify import deduplicate

Progress = Callable[[str], None]
MAX_UNCLASSIFIED_SHARE = 0.25  # above this the model's split of the document is not trusted as complete


def git_revision() -> tuple[str | None, bool | None]:
    """Commit of the agent's own source tree, if it is run from a Git checkout."""
    root = Path(__file__).resolve().parents[3]
    if not (root / ".git").exists():
        return None, None
    try:
        commit = subprocess.run(["git", "-C", str(root), "rev-parse", "--short=12", "HEAD"], capture_output=True,
                                text=True, timeout=10, check=True).stdout.strip()
        status = subprocess.run(["git", "-C", str(root), "status", "--porcelain", "--untracked-files=no"],
                                capture_output=True, text=True, timeout=10, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None, None
    return commit or None, bool(status)


def _title(document: Document) -> str | None:
    for block in document.blocks:
        if block.kind is BlockKind.HEADING:
            return block.text
    return None


def analyse(input_path: str | Path, settings: Settings, provider: Provider, *, trace_dir: Path | None = None,
            resume: bool = False,
            progress: Progress = lambda message: None, sleep: Callable[[float], None] = time.sleep) -> AnalysisRun:
    started = datetime.now().astimezone()
    clock = time.monotonic()
    progress("Чтение и разбор документа…")
    document = load_document(input_path)
    for warning in document.warnings:
        progress(f"Предупреждение: {warning}")

    commit, dirty = git_revision()
    run_id = f"{started.strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:6]}"
    passport = RunPassport(
        run_id=run_id, started_at=started.isoformat(timespec="seconds"), document_name=document.name,
        document_title=_title(document), document_sha256=document.sha256, document_format=document.format,
        agent_version=__version__, git_commit=commit, git_dirty=dirty, mode=provider.mode, provider=provider.name,
        model=provider.model, rubric_version=RUBRIC_VERSION,
    )
    run = AnalysisRun(passport=passport, document=document)
    client = StructuredClient(
        provider=provider, budget=Budget(settings.max_requests, settings.max_total_tokens),
        min_interval_s=settings.min_interval_s, trace_dir=(trace_dir / run_id) if trace_dir else None, sleep=sleep,
        resume=load_resume(trace_dir) if resume and trace_dir else {},
    )
    incomplete: list[str] = []
    if not document.extraction_complete:
        incomplete.append("Текст документа извлечён не полностью: " + " ".join(document.warnings))

    progress(f"Выделение требований ({len(document.blocks)} блоков текста)…")
    run.requirements, run.block_roles, notes = extract_requirements(client, document)
    for note in notes:
        progress(f"Замечание проверки структуры: {note}")
    progress(f"Выделено требований: {len(run.requirements)}.")

    content_blocks = [block for block in document.blocks if block.kind is not BlockKind.HEADING and not block.is_blank]
    unclassified = sum(role is BlockRole.UNCLASSIFIED for role in run.block_roles.values())
    if not run.requirements:
        incomplete.append("Модель не выделила ни одного требования, хотя в документе есть текст: такой результат нельзя "
                          "считать проверкой документа.")
    elif content_blocks and unclassified / len(content_blocks) > MAX_UNCLASSIFIED_SHARE:
        incomplete.append(f"Модель не отнесла ни к требованиям, ни к вспомогательному тексту {unclassified} из "
                          f"{len(content_blocks)} содержательных блоков: покрытие документа не подтверждено.")

    candidates = []
    if run.requirements:
        progress("Проверка каждого требования по критериям качества…")
        run.reviews, found, problems = review_requirements(client, document, run.requirements, settings.review_batch_size)
        candidates.extend(found)
        incomplete.extend(problems)
        progress("Проверка набора требований целиком…")
        run.set_assessments, found, problems = review_set(client, document, run.requirements)
        candidates.extend(found)
        incomplete.extend(problems)

    progress(f"Проверка доказательств: кандидатов {len(candidates)}…")
    rejected = [finding for finding in candidates if not finding.published]
    published, duplicates = deduplicate([finding for finding in candidates if finding.published])
    run.findings = order_and_number(document, published)
    run.rejected_findings = rejected + duplicates
    for number, finding in enumerate(run.rejected_findings, start=1):
        finding.id = f"X-{number:03d}"
    settle_statuses(run.reviews, run.set_assessments, run.findings)

    run.llm_calls = client.records
    passport.model_versions = client.model_versions
    passport.resumed_calls = client.resumed_calls
    passport.incomplete_reasons = incomplete
    passport.status = "INCOMPLETE" if incomplete else "COMPLETED"
    finished = datetime.now().astimezone()
    passport.finished_at = finished.isoformat(timespec="seconds")
    passport.duration_s = round(time.monotonic() - clock, 1)
    run.summary = summarise(run)
    run.readiness = decide(run)
    progress(f"Готово: требований {run.summary.requirements_total}, подтверждённых нарушений {run.summary.findings_total}, "
             f"отклонено кандидатов {run.summary.candidates_rejected}.")
    return run
