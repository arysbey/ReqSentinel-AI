"""Uploads and analysis jobs of the local workspace.

- An upload is validated (extension, size, PDF signature, parsing by the same ingestion code as the CLI) and stored
  under a server-generated directory; the client's file name is reduced to a safe display name.
- One analysis runs at a time (free-tier quota protection). Progress messages are the pipeline's own; cancelling
  is real: the pipeline polls the flag before every model request and stops with an INCOMPLETE result.
- The uploaded file is deleted when its job ends; the saved result keeps the parsed text needed for evidence.
"""
from __future__ import annotations

import dataclasses
import re
import shutil
import threading
import time
import traceback
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from ..cli import write_atomic
from ..config import Settings
from ..errors import InputError, InputTooLarge, ReqSentinelError, UnsupportedFormat
from ..ingest import MAX_PDF_BYTES, MAX_TEXT_BYTES, load_document
from ..llm.base import Provider
from ..models import AnalysisRun
from ..pipeline.run import analyse
from ..report.markdown import render_markdown

ALLOWED_EXTENSIONS = (".md", ".markdown", ".txt", ".pdf")
MAX_UPLOAD_BYTES = MAX_PDF_BYTES
MAX_PENDING_UPLOADS = 20
_UNSAFE = re.compile(r"[^\w.\- ()]+", re.UNICODE)
STAGES = (  # (key, title, prefix of the pipeline's progress message)
    ("parse", "Разбор документа", "Чтение и разбор"),
    ("extract", "Выделение требований", "Выделение требований"),
    ("review", "Проверка каждого требования", "Проверка каждого требования"),
    ("set", "Анализ набора требований", "Анализ набора"),
    ("critic", "Семантическая проверка кандидатов", "Семантическая проверка"),
    ("done", "Отчёт", "Готово"),
)


_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{n}" for n in range(1, 10)), *(f"LPT{n}" for n in range(1, 10))}


def safe_name(name: str) -> str:
    """Display name for an uploaded file: no directories, no control or shell characters, no Windows device names
    (CON, NUL, COM1…), bounded length."""
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    stem, dot, extension = base.rpartition(".")
    if not dot:
        stem, extension = base, ""
    stem = _UNSAFE.sub("_", stem).strip(" ._") or "document"
    if stem.split(".", 1)[0].upper() in _RESERVED:
        stem = "_" + stem
    extension = extension.lower()
    return f"{stem[:100]}.{extension}" if extension else stem[:100]


class WorkspaceBusy(Exception):
    """Another analysis is queued or running."""


def _hide_paths(exc: ReqSentinelError, path: Path, name: str) -> ReqSentinelError:
    """Ingestion messages name the file by its path; the browser gets the display name, never a server path."""
    for text in (str(path), str(path.parent)):
        exc.message = exc.message.replace(text, name)
        exc.hint = exc.hint.replace(text, name) if exc.hint else exc.hint
    return exc


def check_upload(name: str, data: bytes) -> str:
    """Cheap checks before anything is written; the full check is parsing with the CLI's ingestion code."""
    display = safe_name(name)
    extension = "." + display.rsplit(".", 1)[-1] if "." in display else ""
    if extension not in ALLOWED_EXTENSIONS:
        raise UnsupportedFormat(f"Формат «{extension or 'без расширения'}» не поддерживается.",
                                "Загрузите текстовый PDF (.pdf) или Markdown/текст (.md, .markdown, .txt).")
    limit = MAX_PDF_BYTES if extension == ".pdf" else MAX_TEXT_BYTES
    if len(data) > limit:
        raise InputTooLarge(f"Файл слишком большой: {len(data) / 1048576:.1f} МБ при лимите {limit // 1048576} МБ.",
                            "Разделите документ на части.")
    if extension == ".pdf" and not data[:1024].lstrip().startswith(b"%PDF-"):
        raise InputError("Файл имеет расширение .pdf, но не содержит заголовка PDF.", "Проверьте, что файл не повреждён.")
    if extension != ".pdf" and data[:1024].lstrip().startswith(b"%PDF-"):
        raise InputError("Содержимое файла — PDF, а расширение текстовое.", "Сохраните файл с расширением .pdf.")
    return display


@dataclass
class Upload:
    id: str
    name: str
    path: Path
    created: float
    info: dict


@dataclass
class Job:
    id: str
    mode: str
    upload_id: str
    document_name: str
    status: str = "queued"  # queued | running | done | failed | cancelled
    created_at: str = field(default_factory=lambda: datetime.now().astimezone().isoformat(timespec="seconds"))
    finished_at: str | None = None
    stage: str | None = None
    events: list[dict] = field(default_factory=list)
    run_id: str | None = None
    entry_id: str | None = None
    verdict: str | None = None
    error: dict | None = None
    cancel_reason: str | None = None
    started: float = field(default_factory=time.monotonic)

    def public(self) -> dict:
        return {"id": self.id, "mode": self.mode, "document_name": self.document_name, "status": self.status,
                "created_at": self.created_at, "finished_at": self.finished_at, "stage": self.stage,
                "stages": [{"key": key, "title": title} for key, title, _ in STAGES], "events": list(self.events),
                "run_id": self.run_id, "entry_id": self.entry_id, "verdict": self.verdict, "error": self.error,
                "cancel_requested": self.cancel_reason is not None}


class Workspace:
    def __init__(self, artifacts: Path, settings: Settings, provider_factory: Callable[[str], Provider],
                 trace_dir: Path | None = None):
        self.artifacts = artifacts
        self.uploads_dir = artifacts / "web" / "uploads"
        self.runs_dir = artifacts / "web" / "runs"
        self.settings = settings
        self.provider_factory = provider_factory
        self.trace_dir = trace_dir
        self.uploads: dict[str, Upload] = {}
        self.jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="reqsentinel-job")
        # uploads live only as long as the server: files left by an earlier server process are removed
        shutil.rmtree(self.uploads_dir, ignore_errors=True)

    # ------------------------------------------------------------------ uploads
    def add_upload(self, name: str, data: bytes) -> Upload:
        display = check_upload(name, data)
        with self._lock:
            active = self.active_job()
            spare = [upload for upload in self.uploads.values() if not active or upload.id != active.upload_id]
            if len(self.uploads) >= MAX_PENDING_UPLOADS and spare:
                self._drop_upload(min(spare, key=lambda upload: upload.created).id)
            upload_id = uuid.uuid4().hex
        folder = self.uploads_dir / upload_id
        folder.mkdir(parents=True, exist_ok=False)
        path = folder / display
        path.write_bytes(data)
        try:
            document = load_document(path)
        except ReqSentinelError as exc:
            shutil.rmtree(folder, ignore_errors=True)
            raise _hide_paths(exc, path, display) from None
        info = {"upload_id": upload_id, "name": document.name, "format": document.format, "size_bytes": document.size_bytes,
                "sha256": document.sha256, "pages": document.pages, "lines": document.line_count,
                "blocks": len(document.blocks), "sections": len(document.sections),
                "warnings": document.warnings, "extraction_complete": document.extraction_complete,
                "estimate": self.estimate(document)}
        upload = Upload(upload_id, document.name, path, time.time(), info)
        with self._lock:
            self.uploads[upload_id] = upload
        return upload

    def estimate(self, document) -> dict:
        """Request estimate for a live run, the same arithmetic as the quota-budget procedure (an estimate)."""
        from ..pipeline.extract import NORMATIVE

        normative = sum(bool(NORMATIVE.search(block.text)) for block in document.blocks)
        batch = max(1, self.settings.review_batch_size)
        reviews = max(1, -(-normative // batch))
        low = 1 + reviews + 4 + 1
        return {"requests_low": low, "requests_high": low + reviews + 3, "normative_blocks": normative,
                "max_requests": self.settings.max_requests, "max_total_tokens": self.settings.max_total_tokens,
                "note": "Оценка: 1 запрос на выделение требований, по одному на каждые "
                        f"{batch} требований, 4 прохода по набору и проверка кандидатов; повторы после ошибок 429/503 "
                        "добавляются к числу попыток."}

    def _drop_upload(self, upload_id: str) -> None:
        upload = self.uploads.pop(upload_id, None)
        if upload is not None:
            shutil.rmtree(upload.path.parent, ignore_errors=True)

    def delete_upload(self, upload_id: str) -> bool:
        with self._lock:
            known = upload_id in self.uploads
            self._drop_upload(upload_id)
        return known

    # ------------------------------------------------------------------ jobs
    def active_job(self) -> Job | None:
        return next((job for job in self.jobs.values() if job.status in ("queued", "running")), None)

    def start(self, upload_id: str, mode: str) -> Job:
        with self._lock:  # checking for a running job and registering the new one is one step
            if self.active_job() is not None:
                raise WorkspaceBusy
            upload = self.uploads.get(upload_id)
            if upload is None:
                raise KeyError(upload_id)
            job = Job(id=uuid.uuid4().hex[:12], mode=mode, upload_id=upload_id, document_name=upload.name)
            self.jobs[job.id] = job
        self._executor.submit(self._run, job, upload)
        return job

    def cancel(self, job_id: str) -> Job | None:
        job = self.jobs.get(job_id)
        if job is not None and job.status in ("queued", "running"):
            job.cancel_reason = "остановлено кнопкой «Остановить» в интерфейсе"
            self._event(job, "Запрошена остановка: анализ остановится перед следующим обращением к модели.")
        return job

    def _event(self, job: Job, message: str) -> None:
        for key, _title, prefix in STAGES:
            if message.startswith(prefix):
                job.stage = key
        job.events.append({"t": round(time.monotonic() - job.started, 2), "stage": job.stage, "message": message})

    def _run(self, job: Job, upload: Upload) -> None:
        job.status, job.started = "running", time.monotonic()
        try:
            if job.cancel_reason:
                raise _Cancelled
            provider = self.provider_factory(job.mode)
            settings = self.settings if job.mode == "live" else dataclasses.replace(self.settings, min_interval_s=0)
            self._event(job, f"Режим: {provider.mode}. Модель: {provider.model}.")
            run = analyse(upload.path, settings, provider, trace_dir=self.trace_dir if job.mode == "live" else None,
                          progress=lambda message: self._event(job, message), cancel_check=lambda: job.cancel_reason)
            self._save(job, run)
            job.status = "cancelled" if run.passport.usage and run.passport.usage.cancelled else "done"
        except _Cancelled:
            job.status = "cancelled"
            self._event(job, "Анализ отменён до начала: обращений к модели не было.")
        except ReqSentinelError as exc:
            job.status = "failed"
            exc = _hide_paths(exc, upload.path, upload.name)
            job.error = {"code": exc.code, "message": exc.message, "hint": exc.hint}
            self._event(job, f"Ошибка [{exc.code}]: {exc.message}")
        except Exception as exc:  # noqa: BLE001 - a job must end with a visible state, never hang as "running"
            job.status = "failed"
            job.error = {"code": "INTERNAL", "message": f"Внутренняя ошибка: {type(exc).__name__}.",
                         "hint": "Подробности записаны в журнал сервера."}
            traceback.print_exc()
        finally:
            job.finished_at = datetime.now().astimezone().isoformat(timespec="seconds")
            with self._lock:
                self._drop_upload(upload.id)

    def _save(self, job: Job, run: AnalysisRun) -> None:
        folder = self.runs_dir / run.passport.run_id
        write_atomic(folder / "report.json", run.model_dump_json(indent=2))
        write_atomic(folder / "report.md", render_markdown(run))
        job.run_id = run.passport.run_id
        job.entry_id = "web-" + run.passport.run_id.lower()
        job.verdict = run.readiness.verdict.value if run.readiness else None

    def shutdown(self) -> None:
        with self._lock:
            active = self.active_job()
            for job in self.jobs.values():
                if job.status in ("queued", "running"):
                    job.cancel_reason = "сервер остановлен"
            for upload_id in [key for key in self.uploads if not active or key != active.upload_id]:
                self._drop_upload(upload_id)  # a running job removes its own upload when it stops
        self._executor.shutdown(wait=False, cancel_futures=True)


class _Cancelled(Exception):
    pass
