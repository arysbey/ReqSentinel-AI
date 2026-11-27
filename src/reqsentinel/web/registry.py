"""Saved analysis results the workspace can show: historical runs of earlier versions and runs made in this workspace.

A result is looked up by a registry id, never by a path from the request. Loading re-derives the counts and the
readiness verdict with the current code from the saved findings (the findings themselves are not changed): earlier
versions counted every published defect as confirmed, the current code separates confirmed and unverified ones.
The verdict recorded at run time is kept next to the re-derived one.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from ..models import CONFIRMED, AnalysisRun, Assurance, Category, ReadinessDecision, RunMode
from ..pipeline.decide import decide, summarise

SOURCES = (("live", "historical"), ("replay", "historical"), ("web/runs", "workspace"))
_SAFE_ID = re.compile(r"[^a-z0-9.-]+")
OFFICIAL_ID = "official-report"  # cannot collide with a scanned id: those always start with live-, replay- or web-
OFFICIAL_SOURCE = "reports/official-report.json"
OFFICIAL_LABEL = "Официальный отчёт"


@dataclass
class Entry:
    id: str
    kind: str  # "historical" (saved by an earlier version or a CLI run) or "workspace" (made in this interface)
    source: str  # path relative to artifacts/, for display only
    path: Path
    mtime: float = 0.0
    run: AnalysisRun | None = None
    recorded: ReadinessDecision | None = None
    error: str | None = None
    official: bool = False  # the submitted report kept in the repository (one fixed path chosen by the server)


@dataclass
class Registry:
    artifacts: Path
    official: Path | None = None  # set by the server configuration only, never taken from a request
    _entries: dict[str, Entry] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def scan(self) -> list[Entry]:
        found: dict[str, Entry] = {}
        for folder, kind in SOURCES:
            base = self.artifacts / folder
            if not base.is_dir():
                continue
            for report in sorted(base.glob("*/report.json")):
                slug = _SAFE_ID.sub("-", report.parent.name.lower()).strip("-")
                entry_id = f"{folder.split('/')[0]}-{slug}"
                found[entry_id] = Entry(entry_id, kind, f"{folder}/{report.parent.name}/report.json", report)
        if self.official is not None and self.official.is_file():
            found[OFFICIAL_ID] = Entry(OFFICIAL_ID, "historical", OFFICIAL_SOURCE, self.official, official=True)
        with self._lock:
            for entry_id, entry in found.items():
                known = self._entries.get(entry_id)
                if known is not None and known.path == entry.path:
                    found[entry_id] = known
            self._entries = found
            return list(found.values())

    def get(self, entry_id: str) -> Entry | None:
        if entry_id not in self._entries:
            self.scan()
        entry = self._entries.get(entry_id)
        if entry is None:
            return None
        self._load(entry)
        if entry.official and entry.run is None:  # a damaged official report is ignored, not shown as a broken run
            return None
        return entry

    def _load(self, entry: Entry) -> None:
        try:
            mtime = entry.path.stat().st_mtime
        except OSError:
            entry.error, entry.run = "Файл результата недоступен.", None
            return
        if entry.run is not None and entry.mtime == mtime:
            return
        try:
            run = AnalysisRun.model_validate_json(entry.path.read_bytes())
        except (OSError, ValueError) as exc:
            entry.error, entry.run = f"Результат не читается текущей версией: {type(exc).__name__}.", None
            return
        problems = integrity_problems(run)
        if problems:
            entry.error, entry.run = ("Результат не прошёл проверку целостности и не показывается: "
                                      + "; ".join(problems[:3]) + (" …" if len(problems) > 3 else "") + "."), None
            return
        entry.recorded = run.readiness
        run.summary = summarise(run)
        run.readiness = decide(run)
        entry.run, entry.mtime, entry.error = run, mtime, None

    def loaded(self) -> list[Entry]:
        entries = self.scan()
        for entry in entries:
            self._load(entry)
        saved_ids = {entry.run.passport.run_id for entry in entries if entry.run is not None and not entry.official}
        # the official report is listed only when it is readable and the same run is not already saved in artifacts/
        return [entry for entry in entries
                if not entry.official or (entry.run is not None and entry.run.passport.run_id not in saved_ids)]


def integrity_problems(run: AnalysisRun) -> list[str]:
    """Every quotation shown as evidence must be cut from the saved document text of the same result.

    The pipeline stores each verified quotation as an exact substring of its block; a result edited by hand (a changed
    quote, a quote moved to another block, `verified` switched on) breaks that and is refused rather than shown as
    evidence. The check proves internal consistency only: a result rewritten together with its document text passes,
    so the passport's SHA-256 of the source document is the link to the original file.
    """
    blocks = {block.id: block.text for block in run.document.blocks}
    problems = []
    for finding in [*run.findings, *run.rejected_findings]:
        for evidence in finding.evidence:
            span = evidence.span
            if evidence.verified and (span is None or span.quote not in blocks.get(span.block_id, "")):
                problems.append(f"цитата замечания {finding.id} не найдена в тексте документа")
    for requirement in run.requirements:
        for span in requirement.spans:
            if span.quote not in blocks.get(span.block_id, ""):
                problems.append(f"цитата требования {requirement.id} не найдена в тексте документа")
    return problems


def load_saved(path: Path, kind: str = "historical") -> Entry:
    """A saved result outside the registry (CLI `render`); same re-derivation as the workspace."""
    entry = Entry(id=path.parent.name, kind=kind, source=str(path), path=path)
    Registry(path.parent)._load(entry)
    return entry


def provenance_note(entry: Entry) -> str:
    """One sentence that every export of a saved result carries: where it came from and that nothing was re-run."""
    run = entry.run
    assert run is not None
    p = run.passport
    commit = p.git_commit or "коммит неизвестен"
    dirty = " + незакоммиченные изменения" if p.git_dirty else ""
    when = p.started_at.replace("T", " ")[:16]
    kind = ("Исторический прогон" if entry.kind == "historical" else "Прогон из рабочего пространства")
    if entry.official:
        kind = f"Официальный отчёт из репозитория ({OFFICIAL_SOURCE}), сохранённый прогон"
    text = (f"{kind} {p.mode}: модель {p.model}, версия агента {p.agent_version} (коммит {commit}{dirty}), {when}. "
            "Отчёт заново отрисован текущим генератором из сохранённого результата; анализ не повторялся, обращений к "
            "модели при отрисовке не было.")
    if p.mode is not RunMode.LIVE:
        text += f" Режим {p.mode}: это не результат живого обращения к LLM."
    if entry.kind == "historical" and not entry.official:
        text += " Это не итоговый официальный отчёт для сдачи."
    if entry.recorded is not None and run.readiness is not None and (
            entry.recorded.verdict is not run.readiness.verdict or entry.recorded.reasons != run.readiness.reasons):
        text += (" Счётчики и формулировки вывода пересчитаны текущими правилами по тем же замечаниям "
                 f"(при прогоне вывод был: {entry.recorded.verdict}).")
    return text


def overview(entry: Entry) -> dict:
    """Card of one saved result for lists; every number comes from the result itself."""
    if entry.run is None:
        return {"id": entry.id, "kind": entry.kind, "source": entry.source, "error": entry.error,
                "official": entry.official}
    run = entry.run
    p = run.passport
    s = run.summary
    usage = p.usage
    return {
        "id": entry.id, "kind": entry.kind, "source": entry.source, "error": None, "official": entry.official,
        "title": (f"{OFFICIAL_LABEL}: " if entry.official else "") + (p.document_title or p.document_name), "document_name": p.document_name, "document_format": p.document_format,
        "document_sha256": p.document_sha256, "mode": p.mode.value, "provider": p.provider, "model": p.model,
        "model_versions": p.model_versions, "agent_version": p.agent_version, "git_commit": p.git_commit,
        "git_dirty": p.git_dirty, "started_at": p.started_at, "duration_s": p.duration_s, "status": p.status,
        "verdict": run.readiness.verdict.value if run.readiness else None,
        "recorded_verdict": entry.recorded.verdict.value if entry.recorded else None,
        "counts": {
            "requirements": s.requirements_total, "defects": s.findings_total, "established": s.defects_established,
            "critic_supported": s.defects_critic_supported, "unverified": s.defects_unverified,
            "confirmed": s.defects_established + s.defects_critic_supported, "questions": s.questions_total,
            "recommendations": s.recommendations_total, "rejected": s.candidates_rejected,
            "critical": s.findings_by_severity.get("critical", 0), "major": s.findings_by_severity.get("major", 0),
            "minor": s.findings_by_severity.get("minor", 0),
        },
        "usage": None if usage is None else {
            "attempts": usage.fresh_attempts, "failed_attempts": usage.fresh_failed_attempts,
            "tokens": usage.fresh_total_tokens, "usage_complete": usage.fresh_usage_complete,
            "replayed_calls": usage.replayed_calls, "mock_calls": usage.mock_calls, "resumed_calls": usage.resumed_calls,
            "max_requests": usage.max_requests, "max_total_tokens": usage.max_total_tokens,
            "token_overrun": usage.token_overrun, "budget_exhausted": usage.budget_exhausted, "cancelled": usage.cancelled,
        },
        "incomplete_reasons": p.incomplete_reasons,
    }


def quota_events(entries: list[Entry]) -> list[dict]:
    """Quota refusals recorded in saved results (newest first). The server never probes the quota itself."""
    events = []
    for entry in entries:
        if entry.run is None or entry.run.passport.mode is not RunMode.LIVE:
            continue
        for record in entry.run.llm_calls:
            if record.error and ("LLM_QUOTA" in record.error or "429" in record.error):
                events.append({"run": entry.id, "started_at": entry.run.passport.started_at, "stage": record.stage,
                               "model": record.model, "error": record.error[:300]})
    return sorted(events, key=lambda event: event["started_at"], reverse=True)


def published_by_assurance(run: AnalysisRun) -> dict[str, int]:
    counts = {assurance.value: 0 for assurance in Assurance}
    for finding in run.findings:
        if finding.category is Category.DEFECT:
            counts[finding.assurance.value] += 1
    counts["confirmed"] = sum(counts[assurance.value] for assurance in CONFIRMED)
    return counts


def sort_key(entry: Entry) -> str:
    if entry.run is None:
        return ""
    try:
        return datetime.fromisoformat(entry.run.passport.started_at).isoformat()
    except ValueError:
        return entry.run.passport.started_at
